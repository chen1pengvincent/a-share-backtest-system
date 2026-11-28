import React, { useEffect, useMemo, useRef, useState } from "react";
import * as echarts from "echarts/core";
import {
  BarChart,
  CandlestickChart,
  LineChart,
  ScatterChart,
} from "echarts/charts";
import {
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  MarkPointComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import { api, downloadJSON } from "./api.js";
import {
  accountSeries,
  aggregateBars,
  array,
  candidateDifferences,
  displayIndicators,
  factorDistributions,
  finite,
  formulaSeries,
  securitiesIn,
} from "./v04-display.js";

echarts.use([
  BarChart,
  CandlestickChart,
  LineChart,
  ScatterChart,
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  MarkPointComponent,
  CanvasRenderer,
]);
const fmt = (value, digits = 4) =>
  finite(value) === null
    ? "不适用 / 未提供"
    : Number(value).toLocaleString("zh-CN", {
        maximumFractionDigits: typeof digits === "number" ? digits : 4,
      });
const pct = (value) =>
  finite(value) === null
    ? "不适用 / 未提供"
    : `${(Number(value) * 100).toFixed(2)}%`;
const statusText = (value) =>
  ({
    completed: "已完成",
    incomplete: "未完整",
    calculated: "已计算",
    known: "已知",
    unknown: "待核实",
    missing: "缺少资料",
    partial: "部分完整",
    partial_unknown: "部分等待信息尚待核实",
    still_pending: "截至观察日仍待执行",
    pending: "冻结时待执行",
    filled: "已成交",
    excluded: "已排除",
    rejected: "已拒绝",
    expired: "已过期",
    effective: "已有效提交",
    estimated: "已估计探索性区间",
    insufficient_dates: "连续日期不足",
    missing_dependence_inputs: "依赖诊断所需资料不足",
    undefined: "不适用",
    unknown_account_curve: "账户估值不完整",
  })[value] ||
  value ||
  "—";
const reasonText = (value) =>
  ({
    no_positive_pnl: "该口径下没有正盈利，集中度比例不适用",
    account_curve_missing_or_incomplete: "账户逐日估值缺失或不完整",
    account_curve_missing: "尚无账户逐日估值",
    account_dates_not_unique_in_order: "账户日期重复或顺序不明确",
    no_realized_sale_portions: "尚无已卖出并实现盈亏的批次",
    unresolved_realized_sales: "已卖出批次的实际成本或日期尚待核实",
    requires_both_profit_and_loss_or_numeric_range:
      "需要同时有盈利和亏损批次，且数值在可计算范围内",
    no_sales_or_buy_date_outside_observed_calendar:
      "尚无卖出，或买入日不在本次可核验交易日范围内",
    fewer_than_two_observed_closes: "少于两个收盘估值日，不计算年化",
    non_positive_initial_or_ending_equity: "初始或期末权益不为正，年化不适用",
    annualization_outside_finite_numeric_range:
      "年化结果超出可可靠表示的数值范围",
    daily_returns_missing_or_non_positive_denominator:
      "日收益缺失或前一日权益不能作为有效分母",
    zero_variance_or_outside_finite_numeric_range:
      "收益波动为零或结果超出可可靠表示的范围",
    zero_missing_or_nonpositive_drawdown_or_numeric_range:
      "回撤为零、缺失或数值不适用",
    zero_average_equity_or_numeric_range: "平均权益为零或数值不适用",
    non_positive_gross_profit_or_numeric_range: "毛收益不为正或数值不适用",
    realized_cost_or_security_unknown: "实际卖出成本或证券归属尚未核实",
    preceding_session_baseline_not_declared:
      "未登记账户首日前一交易日的指数基准",
    benchmark_same_period_prices_missing: "指数缺少同区间的必要日期，未补值",
    frozen_order_conflict: "同一冻结指令内容冲突",
    frozen_order_missing: "缺少可对应的冻结指令",
    fill_order_identity_mismatch: "成交与冻结指令的证券或方向不一致",
    verified_calendar_missing_or_invalid: "缺少有效交易日历",
    date_outside_verified_calendar: "日期不在已核验交易日历内",
    as_of_before_planned_date: "观察日早于计划执行日",
    fill_before_planned_date: "成交日早于计划执行日",
    opening_suspended: "开盘停牌",
    limit_down: "跌停约束",
    limit_up: "涨停约束",
    unspecified: "原记录未注明原因",
    time: "持仓期限触发",
  })[value] ||
  value ||
  "—";
const short = (value) =>
  String(value || "—").length > 24
    ? `${String(value).slice(0, 8)}…${String(value).slice(-8)}`
    : value || "—";
const safeHTML = (value) =>
  String(value || "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
function Table({ rows, columns, empty = "没有相应记录。" }) {
  const [page, setPage] = useState(0);
  useEffect(() => setPage(0), [rows]);
  if (!rows.length) return <p className="v04-note">{empty}</p>;
  const max = Math.max(0, Math.ceil(rows.length / 30) - 1),
    p = Math.min(page, max);
  return (
    <>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              {columns.map(([key, name]) => (
                <th key={key}>{name}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.slice(p * 30, p * 30 + 30).map((row, index) => (
              <tr key={`${p}-${index}`}>
                {columns.map(([key, , render]) => (
                  <td key={key}>
                    {render
                      ? render(row[key], row)
                      : row[key] === null || row[key] === undefined
                        ? "—"
                        : typeof row[key] === "object"
                          ? JSON.stringify(row[key])
                          : String(row[key] ?? "—")}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > 30 && (
        <div className="v04-pagination">
          <button
            className="button secondary"
            disabled={!p}
            onClick={() => setPage(p - 1)}
          >
            上一页
          </button>
          <span>
            {p + 1} / {max + 1} 页，共 {rows.length} 行
          </span>
          <button
            className="button secondary"
            disabled={p === max}
            onClick={() => setPage(p + 1)}
          >
            下一页
          </button>
        </div>
      )}
    </>
  );
}
function Chart({ option, label, height = 360, onDate }) {
  const element = useRef(null);
  useEffect(() => {
    if (!element.current) return;
    const chart = echarts.init(element.current);
    chart.setOption(option, true);
    if (onDate) chart.on("click", params => onDate(params.data?.event?.date || params.name));
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(element.current);
    return () => {
      observer.disconnect();
      chart.dispose();
    };
  }, [option]);
  return (
    <div
      ref={element}
      role="img"
      aria-label={label}
      className="v04-chart"
      style={{ height }}
    />
  );
}
const line = (name, data, extra = {}) => ({
  name,
  type: "line",
  showSymbol: false,
  connectNulls: false,
  data,
  ...extra,
});
function multiPaneOption(dates, panes) {
  const count = panes.length,
    top = 42,
    bottom = 48,
    available = 100 - (100 * (top + bottom)) / 420,
    pane = available / count;
  return {
    animation: false,
    color: ["#177864", "#c18b32", "#6485a7", "#d06463"],
    legend: { top: 3, type: "scroll" },
    tooltip: { trigger: "axis", axisPointer: { type: "cross" } },
    axisPointer: { link: [{ xAxisIndex: "all" }] },
    grid: panes.map((_, i) => ({
      left: 65,
      right: 30,
      top: `${10 + i * pane}%`,
      height: `${pane - 5}%`,
    })),
    xAxis: panes.map((_, i) => ({
      type: "category",
      data: dates,
      boundaryGap: false,
      gridIndex: i,
      axisLabel: { show: i === count - 1 },
    })),
    yAxis: panes.map((p, i) => ({
      type: "value",
      scale: true,
      gridIndex: i,
      name: p.name,
      splitLine: { lineStyle: { color: "#e8eeea" } },
    })),
    dataZoom: [
      { type: "inside", xAxisIndex: panes.map((_, i) => i) },
      {
        type: "slider",
        xAxisIndex: panes.map((_, i) => i),
        bottom: 5,
        height: 20,
      },
    ],
    series: panes.flatMap((p, i) =>
      p.series.map((s) => ({ ...s, xAxisIndex: i, yAxisIndex: i })),
    ),
  };
}
function AccountChart({ result }) {
  const points = useMemo(() => accountSeries(result), [result]);
  const option = useMemo(
    () =>
      multiPaneOption(
        points.map((p) => p.date),
        [
          {
            name: "净值",
            series: [
              line(
                "账户净值（初始=1）",
                points.map((p) => p.normalized_equity),
              ),
            ],
          },
          {
            name: "回撤 %",
            series: [
              line(
                "距此前峰值回撤 %",
                points.map((p) => p.drawdown_display),
                { areaStyle: { opacity: 0.12 } },
              ),
            ],
          },
          {
            name: "仓位 %",
            series: [
              line(
                "股票市值 / 净值 %",
                points.map((p) => p.exposure_display),
              ),
            ],
          },
        ],
      ),
    [points],
  );
  if (!points.length) return null;
  return (
    <>
      <h3>连续账户净值、回撤与仓位</h3>
      <p className="v04-note">
        基于当次保存的完整逐日估值展示。缺值留空，不连接缺口；缩放只改变可见范围。回撤从初始现金及此前完整净值峰值计算。
      </p>
      <Chart
        option={option}
        height={490}
        label="连续账户净值、回撤与股票仓位联动图"
      />
      <details className="v04-json">
        <summary>逐日现金、权益与持仓估值明细</summary>
        <Table
          rows={points}
          columns={[
            ["date", "估值日"],
            ["cash", "现金", (v) => fmt(v, 2)],
            ["equity", "总权益", (v) => fmt(v, 2)],
            ["holdings_value", "股票市值", (v) => fmt(v, 2)],
            ["receivables", "应收权益", (v) => fmt(v, 2)],
            ["status", "估值状态"],
          ]}
        />
      </details>
    </>
  );
}
const sideText = (value) =>
  ({ buy: "买入", sell: "卖出" })[value] || value || "未提供";
const waitingColumns = [
  ["side", "方向", sideText],
  ["fill_portion_count", "成交份数", (v) => fmt(v, 0)],
  ["known_count", "等待已知份数", (v) => fmt(v, 0)],
  ["unknown_count", "等待未知份数", (v) => fmt(v, 0)],
  ["delayed_count", "已知且延迟份数", (v) => fmt(v, 0)],
  ["average_waiting_sessions", "平均等待交易日", fmt],
  ["maximum_waiting_sessions", "最多等待交易日", fmt],
  ["known_subset_average", "仅已知部分平均等待", fmt],
];
function ExecutionWaiting({ report }) {
  if (!report) return null;
  const detailColumns = [
    ["security_id", "证券"],
    ["side", "方向", sideText],
    ["scheduled_execute_date", "冻结执行日"],
    ["actual_fill_date", "实际成交日"],
    ["as_of", "待执行观察日"],
    ["waiting_sessions", "等待交易日", fmt],
    ["status", "状态", statusText],
    ["reason", "未知原因", reasonText],
    ["signal_reason", "原信号原因", reasonText],
    ["order_id", "冻结指令", short],
  ];
  return (
    <details className="v04-json">
      <summary>成交等待：冻结执行日与实际结果</summary>
      <p className="v04-note">
        {report.definition?.basis}
        。这里描述已观察到的等待与实际失败核验；不推定如果提前成交会产生多少收益。未知等待不填0，没有成交时平均值不适用。
      </p>
      <p>
        记录完整性：{statusText(report.status)}；仍待执行：
        {fmt(report.pending_count, 0)} 条。
      </p>
      <Table
        rows={Object.entries(report.by_side || {}).map(([side, value]) => ({
          side,
          ...value,
        }))}
        columns={waitingColumns}
      />
      <h4>已成交指令等待明细</h4>
      <Table rows={array(report.fill_details)} columns={detailColumns} />
      <h4>截至观察日仍待执行</h4>
      <Table rows={array(report.pending_details)} columns={detailColumns} />
      <h4>实际核验失败原因次数</h4>
      <Table
        rows={Object.entries(
          report.observed_failed_attempt_reason_counts || {},
        ).map(([reason, count]) => ({ reason, count }))}
        columns={[
          ["reason", "原件原因", reasonText],
          ["count", "已记录次数", (v) => fmt(v, 0)],
        ]}
        empty="没有已记录的失败核验；这不代表所有未记录情形均可成交。"
      />
      <details>
        <summary>全部等待、核验尝试与日历依据</summary>
        <pre>{JSON.stringify(report, null, 2)}</pre>
      </details>
    </details>
  );
}
function Metrics({ result }) {
  const metrics = result.metrics || {};
  const items = [
    ["net_return", "累计净收益", pct],
    ["annualized_return", "年化收益", pct],
    ["max_drawdown", "最大回撤", pct],
    ["sharpe", "夏普", fmt],
    ["calmar", "卡玛", fmt],
    ["realized_win_rate", "已卖出部分胜率", pct],
    ["payoff_ratio", "已实现盈亏比", fmt],
    ["average_holding_sessions", "平均持有交易日", fmt],
    ["turnover", "区间双边换手", pct],
    ["annual_turnover", "年化双边换手", pct],
    ["total_fees", "费用合计", (v) => fmt(v, 2)],
    ["fee_to_gross_profit", "费用 / 毛收益", pct],
    ["fill_count", "成交笔数", (v) => fmt(v, 0)],
  ];
  return (
    <>
      {result.timeline?.execution_observation_end && (
        <p className="v04-note">
          信号范围：{result.timeline.decision_start_date} 至{" "}
          {result.timeline.decision_end_date}。 执行及估值计划观察到{" "}
          {result.timeline.execution_observation_end}
          ；最后观察日只处理已冻结指令和账户权益，不产生新信号。
          已保存的最后估值日为 {result.timeline.last_valuation_date || "尚无"}。
          完整报告的收益与费用包含该观察日；未完成时，以保存的逐日记录为准。
        </p>
      )}
      <div className="v04-metrics">
        {items.map(([key, name, format]) => (
          <div key={key}>
            <span>{name}</span>
            <strong>{format(metrics[key])}</strong>
            {finite(metrics[key]) === null && (
              <small>
                {metrics.metric_availability?.[key]?.reason
                  ? reasonText(metrics.metric_availability[key].reason)
                  : metrics.not_applicable?.[key] ||
                    metrics.unavailable_reasons?.[key] ||
                    "该次报告未提供可核验数值"}
              </small>
            )}
          </div>
        ))}
      </div>
      <ExecutionWaiting report={metrics.execution_delays} />
      {metrics.metric_policy && (
        <details className="v04-json">
          <summary>绩效统计口径、年化与不适用原因</summary>
          <pre>{JSON.stringify(metrics.metric_policy, null, 2)}</pre>
        </details>
      )}
      {metrics.metric_definitions && (
        <details className="v04-json">
          <summary>指标定义版本与具体计算公式</summary>
          <p>
            定义版本：{metrics.metric_definition_version}；内容校验：
            {metrics.metric_definitions_sha256}
          </p>
          <pre>{JSON.stringify(metrics.metric_definitions, null, 2)}</pre>
        </details>
      )}
      {metrics.monthly_account && (
        <details className="v04-json">
          <summary>连续账户的逐月分段结果</summary>
          <p className="v04-note">
            每段承接上一个观察日的净资产，首段承接初始现金；没有重新开户或强制月末清仓。区间首尾所在月份可能只有部分日期。
          </p>
          <p>
            完整性：{statusText(metrics.monthly_account.status)}
            {metrics.monthly_account.reason
              ? `；原因：${reasonText(metrics.monthly_account.reason)}`
              : ""}
          </p>
          <Table
            rows={array(metrics.monthly_account.segments)}
            columns={[
              ["month", "月份"],
              ["start_date", "首日"],
              ["end_date", "末日"],
              ["period_count", "观察日数"],
              ["status", "完整性", statusText],
              ["beginning_equity", "承接权益", (v) => fmt(v, 2)],
              ["ending_equity", "期末权益", (v) => fmt(v, 2)],
              ["net_return", "分段净收益", pct],
              ["max_drawdown", "段内最大回撤", pct],
              ["total_fees", "费用", (v) => fmt(v, 2)],
              ["fill_count", "成交笔数"],
              ["realized_price_pnl", "已实现价差净额", (v) => fmt(v, 2)],
            ]}
          />
        </details>
      )}
      {metrics.return_concentration && (
        <details className="v04-json">
          <summary>盈利来自哪些日期和证券</summary>
          <p className="v04-note">
            集中度以正盈利合计为分母。按日账户盈亏包含整体账户变化；证券维度仅统计已卖出部分的价差，未包括分红和未卖出持仓，两者不能混作同一口径。
          </p>
          {[
            ["account_daily_profit", "账户按日盈利"],
            ["realized_security_profit", "已实现证券价差盈利"],
          ].map(([key, name]) => {
            const item = metrics.return_concentration[key];
            if (!item) return null;
            return (
              <section key={key}>
                <h4>{name}</h4>
                <p>
                  状态：{statusText(item.status)}
                  {item.reason ? `；原因：${reasonText(item.reason)}` : ""}
                </p>
                <Table
                  rows={[item]}
                  columns={[
                    ["positive_pnl_total", "正盈利合计", (v) => fmt(v, 2)],
                    ["loss_pnl_total", "亏损绝对值合计", (v) => fmt(v, 2)],
                    ["net_pnl_total", "净盈亏", (v) => fmt(v, 2)],
                    ["top_1_share", "最大一项占正盈利", pct],
                    ["top_5_share", "最大五项占正盈利", pct],
                    ["herfindahl", "份额平方和", fmt],
                  ]}
                />
                <Table
                  rows={array(item.contributions)}
                  columns={[
                    ["key", key === "account_daily_profit" ? "日期" : "证券"],
                    ["pnl", "净盈亏", (v) => fmt(v, 2)],
                    ["positive_profit_share", "占正盈利", pct],
                  ]}
                />
              </section>
            );
          })}
        </details>
      )}
      {metrics.benchmark_status && (
        <Table
          rows={Object.entries(metrics.benchmark_status).map(([id, value]) => ({
            id,
            ...value,
          }))}
          columns={[
            [
              "id",
              "基准",
              (v) => ({ CSI300: "沪深300", CSI_ALL: "中证全指" })[v] || v,
            ],
            ["status", "可用状态", statusText],
            ["reason", "原因"],
          ]}
        />
      )}
      {array(metrics.benchmark_comparisons).length > 0 && (
        <details className="v04-json">
          <summary>同区间基准收益与账户差异</summary>
          <p className="v04-note">
            分别列出价格指数与全收益指数。指数起点使用登记的前一交易日版本；缺失日期不向前填值。超额收益是账户净收益减指数收益，不表示风险调整后的收益。
          </p>
          <Table
            rows={metrics.benchmark_comparisons}
            columns={[
              [
                "series_id",
                "指数",
                (v) => ({ CSI300: "沪深300", CSI_ALL: "中证全指" })[v] || v,
              ],
              [
                "kind",
                "口径",
                (v) =>
                  ({ price_index: "价格指数", total_return: "全收益指数" })[
                    v
                  ] || v,
              ],
              ["version", "版本", short],
              ["status", "指数资料状态", statusText],
              ["comparison_status", "可比状态", statusText],
              ["baseline_date", "基准起点"],
              ["start_date", "账户首日"],
              ["end_date", "账户末日"],
              ["net_return", "指数收益", pct],
              ["account_net_return", "账户净收益", pct],
              ["excess_return", "账户减指数", pct],
              ["reason", "原因"],
              ["missing_dates", "缺少日期", (v) => array(v).join("、") || "—"],
            ]}
          />
          <details>
            <summary>逐日对照、原件和版本校验</summary>
            <pre>{JSON.stringify(metrics.benchmark_comparisons, null, 2)}</pre>
          </details>
        </details>
      )}
      {result.benchmarks || metrics.benchmarks ? (
        <details className="v04-json">
          <summary>沪深300、中证全指与价格 / 全收益口径</summary>
          <pre>
            {JSON.stringify(result.benchmarks || metrics.benchmarks, null, 2)}
          </pre>
        </details>
      ) : !array(metrics.benchmark_comparisons).length ? (
        <p className="v04-note">
          该次报告未提供沪深300、中证全指的完整基准对照。价格指数和含分红再投资的全收益指数不会互相替代。
        </p>
      ) : null}
    </>
  );
}
function Diagnostics({ result, onSecurity }) {
  const daily = array(result.diagnostics?.daily),
    distributions = useMemo(
      () => result.factor_distributions || factorDistributions(result.rows),
      [result.rows, result.factor_distributions],
    );
  const groups = [
    ...new Set(daily.flatMap((d) => array(d.groups).map((g) => g.group))),
  ].sort((a, b) => a - b);
  const option = useMemo(
    () =>
      multiPaneOption(
        daily.map((d) => d.date),
        [
          {
            name: "Rank IC",
            series: [
              line(
                "日截面 Rank IC",
                daily.map((d) => finite(d.rank_ic)),
              ),
            ],
          },
          {
            name: "标签收益 %",
            series: groups.map((group) =>
              line(
                `分组 ${group} 标签均值 %`,
                daily.map((d) => {
                  const v = finite(
                    array(d.groups).find((g) => g.group === group)
                      ?.mean_label_return,
                  );
                  return v === null ? null : v * 100;
                }),
              ),
            ),
          },
        ],
      ),
    [result],
  );
  if (!result.diagnostics) return null;
  return (
    <>
      <h3>因子覆盖、分布与标签诊断</h3>
      <div className="v04-metrics">
        <div>
          <span>平均 Rank IC</span>
          <strong>{fmt(result.diagnostics.mean_rank_ic)}</strong>
        </div>
        <div>
          <span>可计算相关的日期数</span>
          <strong>{fmt(result.diagnostics.valid_ic_dates, 0)}</strong>
        </div>
        <div>
          <span>独立样本数</span>
          <strong>{fmt(result.diagnostics.independent_sample_count, 0)}</strong>
          <small>股票数 × 日期数不等于独立样本数</small>
        </div>
      </div>
      <p className="v04-note">
        分组收益是未来标签的统计描述，未扣可执行账户费用，不能看作可交易多空收益。每个日期独立分组，不把分组均值累乘成账户净值。
      </p>
      {result.diagnostics.date_dependence && (
        <details className="v04-json" open>
          <summary>按日期区块核对结果的不确定性</summary>
          <Table
            rows={[result.diagnostics.date_dependence]}
            columns={[
              ["status", "诊断状态", statusText],
              [
                "selected_dates",
                "选定连续段日期数",
                (v) => (Array.isArray(v) ? v.length : "未提供"),
              ],
              ["block_length_sessions", "每区块交易日数", (v) => fmt(v, 0)],
              ["minimum_dates", "至少需要日期数", (v) => fmt(v, 0)],
              [
                "interval",
                "95%探索性区间",
                (v) => (v ? `${fmt(v.lower)} 至 ${fmt(v.upper)}` : "未计算"),
              ],
              ["reason", "未计算原因"],
              ["independent_sample_count", "独立样本数", (v) => fmt(v, 0)],
            ]}
          />
          <p className="v04-note">
            区间只对应明确选出的连续有效日期段；缺失日会打断连续段。日期数、区块数不表示独立样本数，也没有消除多次尝试后挑选结果的偏差。
          </p>
          <details>
            <summary>选定日期、区块方法与完整假设</summary>
            <pre>
              {JSON.stringify(result.diagnostics.date_dependence, null, 2)}
            </pre>
          </details>
        </details>
      )}
      <Chart
        option={option}
        height={420}
        label="因子每日 Rank IC 与分组标签收益图"
      />
      <Table
        rows={distributions}
        columns={[
          ["date", "日期"],
          ["requested", "应纳样本"],
          ["known", "因子已知"],
          ["mature", "标签成熟"],
          ["minimum", "因子最小", fmt],
          ["median", "因子中位", fmt],
          ["maximum", "因子最大", fmt],
        ]}
      />
      <h4>每日相关、分组与缺失原因</h4>
      <Table
        rows={daily}
        columns={[
          ["date", "日期"],
          ["valid_samples", "有效样本"],
          ["rank_ic", "Rank IC", fmt],
          ["high_minus_low", "高减低标签均值", pct],
          ["status", "状态"],
          ["reason", "原因"],
        ]}
      />
      <h4>排名稳定性</h4>
      <Table
        rows={array(result.rank_stability)}
        columns={[
          ["date", "日期"],
          ["common_count", "共有证券"],
          ["rank_stability", "排名稳定性", fmt],
        ]}
      />
      <h4>单个证券追溯</h4>
      <p className="v04-note">
        选择证券打开其当次版本行情和因子原值；原始结果表仍完整保留。
      </p>
      <div className="v04-security-buttons">
        {securitiesIn(result)
          .slice(0, 40)
          .map((sid) => (
            <button
              key={sid}
              className="table-link"
              onClick={() => onSecurity(sid)}
            >
              {sid}
            </button>
          ))}
      </div>
    </>
  );
}
export function PriceTrace({ report, result, selected, onSelect, chartBase, focusDay, onDate }) {
  const [basis, setBasis] = useState("raw"),
    [data, setData] = useState(null),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [overlay, setOverlay] = useState("ma"),
    [sub, setSub] = useState("volume"),
    [search, setSearch] = useState("");
  const [interval, setInterval] = useState("day");
  const [formulaText, setFormulaText] = useState(
    "MA(CLOSE,10) / MA(CLOSE,60) - 1",
  );
  const [formula, setFormula] = useState("");
  const [formulaError, setFormulaError] = useState("");
  const ids = useMemo(() => securitiesIn(result), [result]);
  useEffect(() => {
    if (!ids.includes(selected)) onSelect(ids[0] || "");
  }, [result, ids, selected, onSelect]);
  useEffect(() => {
    let live = true;
    setData(null);
    setError("");
    if (!selected || !report.id) return;
    setBusy(true);
    const query = new URLSearchParams({ security_id: selected, basis });
    if (result.strategy_version)
      query.set("strategy_version", result.strategy_version);
    api(
      `${chartBase || `/v04/${report.kind === "v04_daily" ? "daily" : "runs"}/${encodeURIComponent(report.id)}`}/chart?${query}`,
    )
      .then((value) => {
        if (live) setData(value);
      })
      .catch((e) => {
        if (live) setError(e.message);
      })
      .finally(() => {
        if (live) setBusy(false);
      });
    return () => {
      live = false;
    };
  }, [report.id, report.kind, result.strategy_version, selected, basis, chartBase]);
  const dataRows = array(data?.rows),
    displayRows = useMemo(
      () => aggregateBars(dataRows, interval),
      [data, interval],
    ),
    indicators = useMemo(
      () => displayIndicators(displayRows),
      [data, interval],
    );
  const custom = useMemo(() => {
    if (!formula) return null;
    try {
      return formulaSeries(formula, displayRows);
    } catch {
      return null;
    }
  }, [formula, data, interval]);
  const metadata = array(data?.securities),
    byId = new Map(metadata.map((s) => [s.security_id, s]));
  const choices = [
    ...new Set([...ids, ...metadata.map((s) => s.security_id)]),
  ].filter((sid) =>
    [
      sid,
      byId.get(sid)?.code,
      byId.get(sid)?.name,
      ...array(byId.get(sid)?.aliases),
    ]
      .join(" ")
      .toLowerCase()
      .includes(search.toLowerCase()),
  );
  const option = useMemo(() => {
    const dates = displayRows.map((r) => r.date),
      lookup = new Map(dataRows.map((r) => [r.date, r])),
      category = new Map(
        displayRows.flatMap((r) => r.source_dates.map((day) => [day, r.date])),
      );
    const candle = {
      name: `行情（${basis === "raw" ? "原价" : basis === "forward" ? "前复权" : "后复权"}）`,
      type: "candlestick",
      data: displayRows.map((r) =>
        [r.open, r.close, r.low, r.high].map(finite),
      ),
      itemStyle: {
        color: "#d05d55",
        color0: "#1c8a6e",
        borderColor: "#d05d55",
        borderColor0: "#1c8a6e",
      },
    };
    const main = [candle];
    const add = (key, name) => main.push(line(name, indicators[key] || []));
    if (overlay === "ma") {
      add("ma5", "MA5");
      add("ma20", "MA20");
      add("ma60", "MA60");
    }
    if (overlay === "bbi") {
      add("bbi", "BBI展示值");
      add("ma60", "MA60");
    }
    if (overlay === "boll") {
      add("boll_mid", "BOLL中轨");
      add("boll_upper", "BOLL上轨");
      add("boll_lower", "BOLL下轨");
    }
    const markers = [
      ...array(data?.signals).map((s) => ({
        ...s,
        series: "T日信号",
        value: finite(lookup.get(s.date)?.close),
        symbol: "triangle",
      })),
      ...array(data?.fills).map((s) => {
        const row = lookup.get(s.date || s.execute_date || s.execution_date);
        const raw = finite(s.price ?? s.fill_price),
          ratio =
            finite(row?.raw_close) > 0 && finite(row?.close) !== null
              ? finite(row.close) / finite(row.raw_close)
              : basis === "raw"
                ? 1
                : null;
        return {
          ...s,
          date: s.date || s.execute_date || s.execution_date,
          series: s.side === "sell" ? "E日卖出" : "E日买入",
          value: raw !== null && ratio !== null ? raw * ratio : null,
          symbol: s.side === "sell" ? "arrow" : "pin",
        };
      }),
    ];
    for (const name of ["T日信号", "E日买入", "E日卖出"]) {
      const values = markers.filter(
        (m) => m.series === name && m.value !== null && lookup.has(m.date),
      );
      main.push({
        name,
        type: "scatter",
        symbol: values[0]?.symbol || "circle",
        symbolSize: name === "T日信号" ? 9 : 13,
        data: values.map((m) => ({
          value: [category.get(m.date), m.value],
          event: m,
        })),
        tooltip: {
          formatter: (p) =>
            `${name}<br/>${safeHTML(p.data.event.date)}<br/>${safeHTML(p.data.event.reason || p.data.event.kind || "")}`,
        },
      });
    }
    let secondary = [
      {
        name: "成交量",
        type: "bar",
        data: displayRows.map((r) => finite(r.volume)),
      },
    ];
    if (sub === "macd")
      secondary = [
        line("DIF", indicators.dif),
        line("DEA", indicators.dea),
        { name: "MACD", type: "bar", data: indicators.macd },
      ];
    if (sub === "rsi") secondary = [line("RSI14", indicators.rsi)];
    if (sub === "kdj")
      secondary = [
        line("K9", indicators.K),
        line("D9", indicators.D),
        line("J9（不截断）", indicators.J),
      ];
    if (sub === "custom")
      secondary = [
        line("自定义展示公式", custom || displayRows.map(() => null)),
      ];
    const value = multiPaneOption(dates, [
      { name: "所选价格", series: main },
      {
        name: sub === "volume" ? "成交量" : sub.toUpperCase(),
        series: secondary,
      },
    ]);
    const focused = dates.indexOf(category.get(focusDay));
    if (focused >= 0) value.dataZoom = value.dataZoom.map(zoom => ({...zoom,
      startValue: Math.max(0, focused - 50), endValue: Math.min(dates.length - 1, focused + 30)}));
    return value;
  }, [data, basis, overlay, sub, indicators, interval, custom, focusDay]);
  if (!ids.length) return null;
  return (
    <>
      <h3>同一证券的信号、成交与行情追溯</h3>
      <div className="v04-grid">
        <label className="field">
          <span>观察周期</span>
          <select
            aria-label="观察周期" value={interval}
            onChange={(e) => setInterval(e.target.value)}
          >
            <option value="day">日线</option>
            <option value="week">周线</option>
            <option value="month">月线</option>
          </select>
        </label>
        <label className="field">
          <span>搜索代码、名称或历史别名</span>
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="在当次版本证券中查找"
          />
        </label>
        <label className="field">
          <span>查看证券</span>
          <select aria-label="查看证券" value={selected} onChange={(e) => onSelect(e.target.value)}>
            {choices.map((sid) => (
              <option key={sid} value={sid}>
                {byId.get(sid)?.code || sid} {byId.get(sid)?.name || ""}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>图表价格口径</span>
          <select aria-label="图表价格口径" value={basis} onChange={(e) => setBasis(e.target.value)}>
            <option value="raw">不复权原价</option>
            <option value="forward">前复权（固定当次锚点）</option>
            <option value="backward">后复权（固定当次锚点）</option>
          </select>
        </label>
        <label className="field">
          <span>主图展示指标</span>
          <select aria-label="主图展示指标" value={overlay} onChange={(e) => setOverlay(e.target.value)}>
            <option value="ma">MA5 / MA20 / MA60</option>
            <option value="bbi">BBI / MA60</option>
            <option value="boll">布林线（20, 2）</option>
            <option value="none">不叠加</option>
          </select>
        </label>
        <label className="field">
          <span>副图展示指标</span>
          <select aria-label="副图展示指标" value={sub} onChange={(e) => setSub(e.target.value)}>
            <option value="volume">成交量</option>
            <option value="macd">MACD（12, 26, 9）</option>
            <option value="rsi">RSI14</option>
            <option value="kdj">KDJ（9, 3, 3）</option>
            <option value="custom">自定义展示公式</option>
          </select>
        </label>
      </div>
      <details className="v04-json">
        <summary>配置受支持的自定义展示指标</summary>
        <p className="v04-note">
          支持 OPEN、HIGH、LOW、CLOSE、VOLUME、AMOUNT，MA / EMA / REF /
          ABS，括号和四则运算。窗口为1至2500；不执行脚本、不支持未来引用。公式只供观察，不改变保存的策略。
        </p>
        <label className="field">
          <span>展示公式</span>
          <input
            value={formulaText}
            onChange={(e) => setFormulaText(e.target.value)}
          />
        </label>
        <button
          className="button secondary"
          disabled={!data}
          onClick={() => {
            try {
              formulaSeries(formulaText, displayRows);
              setFormula(formulaText);
              setSub("custom");
              setFormulaError("");
            } catch (e) {
              setFormulaError(e.message);
            }
          }}
        >
          校验并显示公式
        </button>
        {formulaError && (
          <p className="notice danger" role="alert">
            {formulaError}
          </p>
        )}
      </details>
      {busy && <p role="status">正在读取当次保存的行情版本…</p>}
      {error && (
        <p role="alert" className="notice danger">
          图表读取未完成：{error}
        </p>
      )}
      {data && (
        <>
          <p className="v04-note">
            当次数据：{short(data.dataset_id)} · 策略：{short(data.strategy_version)} ·
            证据：{data.evidence_kind} · 固定锚点：
            {data.anchor && typeof data.anchor === "object"
              ? JSON.stringify(data.anchor)
              : data.anchor || "原价无复权锚点"}
            。报价与下表始终显示原价。缩放不重算整段历史指标。
          </p>
          <details><summary>完整数据版本</summary><code>{data.dataset_id}</code></details>
          {(report.kind === "v04_daily" || chartBase) && (
            <p className="v04-note">{data.interpretation}</p>
          )}
          {interval !== "day" && (
            <p className="v04-note">
              周/月线按当次完整日线聚合。首尾周期可能尚未结束或被资料范围截断，标为“边界完整性未核验”；若周期内任一应有日线缺失，整根价格留空。它们仅供观察，不产生盘中或周期交易信号。
            </p>
          )}
          {formula && sub === "custom" && (
            <p className="v04-note">
              当前展示公式：{formula}。以所选周期的完整输入计算。
            </p>
          )}
          <Chart
            option={option}
            label={`证券${interval === "day" ? "日" : interval === "week" ? "周" : "月"}线 K 线、固定口径指标、T 日信号和 E 日成交联动图`}
            height={550}
            onDate={onDate}
          />
          <p className="v04-note">
            展示指标版本 display-v1：均线为完整窗口算术均值；BBI 为 MA3/6/12/24
            均值；布林线为20期均值 ±
            2倍总体标准差；MACD首个有效收盘初始化EMA；RSI14用Wilder平滑；KDJ9初始K/D为50，J不截断。缺值与预热保持空白。它们是图表观察值，不能替代该策略保存的指标初始化与原始判断证据。
          </p>
          <div className="v04-actions">
            <button
              className="button secondary"
              onClick={() =>
                downloadJSON(`v04-chart-${selected}-${basis}.json`, {
                  ...data,
                  display_contract: {
                    version: "display-v1",
                    interval,
                    overlay,
                    sub,
                    formula,
                  },
                  aggregated_rows: displayRows,
                })
              }
            >
              导出完整图表输入与版本
            </button>
          </div>
          <details className="v04-json">
            <summary>完整原价行情、日期与成交量额明细</summary>
            <Table
              rows={dataRows}
              columns={[
                ["date", "实际行情日期"],
                [
                  "raw_open",
                  "原始开盘",
                  (v, r) => fmt(v ?? (basis === "raw" ? r.open : null)),
                ],
                [
                  "raw_high",
                  "原始最高",
                  (v, r) => fmt(v ?? (basis === "raw" ? r.high : null)),
                ],
                [
                  "raw_low",
                  "原始最低",
                  (v, r) => fmt(v ?? (basis === "raw" ? r.low : null)),
                ],
                [
                  "raw_close",
                  "原始收盘",
                  (v, r) => fmt(v ?? (basis === "raw" ? r.close : null)),
                ],
                ["volume", "成交量", (v) => fmt(v, 0)],
                ["amount", "成交额", (v) => fmt(v, 2)],
                ["status", "数据状态"],
              ]}
            />
          </details>
          <details className="v04-json">
            <summary>T信号、E成交与历史策略原始证据</summary>
            <pre>
              {JSON.stringify(
                {
                  signals: data.signals,
                  fills: data.fills,
                  indicators: data.indicators,
                  interpretation: data.interpretation,
                },
                null,
                2,
              )}
            </pre>
          </details>
        </>
      )}
    </>
  );
}

export function V04ReportViews({ report }) {
  const outcome = report.result || report;
  const results = array(outcome.results).length ? outcome.results : [outcome];
  const [index, setIndex] = useState(0),
    [security, setSecurity] = useState("");
  useEffect(() => {
    setIndex(0);
  }, [report.id]);
  const result = results[Math.min(index, results.length - 1)];
  const compareRows = useMemo(
    () =>
      results.map((r, i) => ({
        name: i === 0 ? "基线" : `变体 ${i}`,
        strategy_version: r.strategy_version,
        status: r.status,
        ...r.metrics,
      })),
    [outcome],
  );
  const differences = useMemo(
    () =>
      results.length > 1 && index > 0
        ? candidateDifferences(results[0], result)
        : [],
    [outcome, index],
  );
  const daily = useMemo(
    () =>
      array(result.daily).map((day) => ({
        date: day.date,
        base:
          day.evaluation?.row_counts?.base_hits ??
          array(day.evaluation?.base_hits).length,
        candidates:
          day.evaluation?.row_counts?.candidates ??
          array(day.evaluation?.candidates).length,
        orders: array(day.draft?.orders).length,
        status: day.evaluation?.status || day.status || "未保存",
        missing: day.evaluation?.missing,
      })),
    [result],
  );
  return (
    <div className="v04-report-views">
      {outcome.research_attempts && (
        <details className="v04-json" open>
          <summary>已经尝试过多少次研究</summary>
          <Table
            rows={[outcome.research_attempts]}
            columns={[
              ["search_attempt_count", "研究尝试", (v) => fmt(v, 0)],
              ["technical_retry_count", "技术重试", (v) => fmt(v, 0)],
              ["offline_reproduction_count", "离线复算", (v) => fmt(v, 0)],
              [
                "same_question_attempt_count",
                "同一问题的研究尝试",
                (v) => fmt(v, 0),
              ],
              [
                "unique_request_configuration_count",
                "不同请求配置",
                (v) => fmt(v, 0),
              ],
            ]}
          />
          <p className="v04-note">{outcome.research_attempts.interpretation}</p>
          <details>
            <summary>全部已保存尝试、日期范围和版本</summary>
            <Table
              rows={array(outcome.research_attempts.attempts)}
              columns={[
                ["root_task_id", "原始任务", short],
                ["question", "研究问题"],
                [
                  "purpose",
                  "用途",
                  (v) =>
                    v === "offline_reproduction" ? "离线复算" : "研究尝试",
                ],
                ["start_date", "开始日"],
                ["end_date", "结束日"],
                ["technical_retry_count", "技术重试", (v) => fmt(v, 0)],
                ["strategy_versions", "所比较策略版本"],
                ["configuration_sha256", "请求配置摘要", short],
              ]}
            />
            <pre>{JSON.stringify(outcome.research_attempts, null, 2)}</pre>
          </details>
        </details>
      )}
      {results.length > 1 && (
        <>
          <h3>基线与明确变体比较</h3>
          <p className="v04-note">
            列出全部比较结果。排序与历史表现不自动决定采用；改变多个维度时，差异不能全部归因于因子。
          </p>
          <Table
            rows={compareRows}
            columns={[
              ["name", "比较对象"],
              ["strategy_version", "版本", short],
              ["status", "完整性", statusText],
              ["net_return", "累计净收益", pct],
              ["max_drawdown", "最大回撤", pct],
              ["total_fees", "费用", (v) => fmt(v, 2)],
              ["fill_count", "成交笔数", (v) => fmt(v, 0)],
            ]}
          />
          <Table
            rows={array(outcome.attribution)}
            columns={[
              ["strategy_version", "变体版本", short],
              [
                "changed_dimensions",
                "相对基线改变",
                (v) =>
                  array(v)
                    .map(
                      (key) =>
                        ({
                          factor_layers: "因子作用层",
                          entry: "入场规则",
                          exit: "退出规则",
                          portfolio: "仓位规则",
                          execution: "执行与费用",
                          universe: "股票范围",
                          price_basis: "价格口径",
                          source: "Python源码",
                          parameters: "Python参数",
                          kind: "策略类型",
                        })[key] || key,
                    )
                    .join("、"),
              ],
              ["net_return_difference", "净收益差", pct],
              [
                "factor_only_comparison",
                "仅因子层变化",
                (v) => (v ? "是" : "否"),
              ],
              ["interpretation", "解释限制"],
            ]}
          />
          {array(outcome.attribution).some(
            (row) => row.all_definition_changes || row.metadata_changes,
          ) && (
            <details className="v04-json">
              <summary>全部定义差异与说明信息差异</summary>
              <pre>
                {JSON.stringify(
                  outcome.attribution.map((row) => ({
                    strategy_version: row.strategy_version,
                    all_definition_changes: row.all_definition_changes,
                    metadata_changes: row.metadata_changes,
                  })),
                  null,
                  2,
                )}
              </pre>
            </details>
          )}
          {array(outcome.attribution).some(
            (row) => row.execution_delay_comparison,
          ) && (
            <details className="v04-json">
              <summary>基线与变体的成交等待比较</summary>
              <p className="v04-note">
                比较冻结执行日到真实成交日的交易日等待，以及已观察到的失败原因；不推定等待带来的反事实收益。
              </p>
              <Table
                rows={array(outcome.attribution).flatMap((row) =>
                  ["baseline", "variant"].flatMap((group) =>
                    Object.entries(
                      row.execution_delay_comparison?.[group] || {},
                    ).map(([side, value]) => ({
                      strategy_version: row.strategy_version,
                      group,
                      side,
                      ...value,
                    })),
                  ),
                )}
                columns={[
                  ["strategy_version", "对应变体", short],
                  [
                    "group",
                    "比较对象",
                    (v) => (v === "baseline" ? "基线" : "变体"),
                  ],
                  ...waitingColumns,
                ]}
              />
              <Table
                rows={array(outcome.attribution).flatMap((row) =>
                  ["baseline", "variant"].flatMap((group) =>
                    Object.entries(
                      row.execution_delay_comparison?.[
                        `${group}_failed_attempt_reasons`
                      ] || {},
                    ).map(([reason, count]) => ({
                      strategy_version: row.strategy_version,
                      group,
                      reason,
                      count,
                    })),
                  ),
                )}
                columns={[
                  ["strategy_version", "对应变体", short],
                  [
                    "group",
                    "比较对象",
                    (v) => (v === "baseline" ? "基线" : "变体"),
                  ],
                  ["reason", "实际失败原因", reasonText],
                  ["count", "已记录次数", (v) => fmt(v, 0)],
                ]}
              />
            </details>
          )}
          <label className="field">
            <span>查看哪个比较对象的完整轨迹</span>
            <select
              value={index}
              onChange={(e) => setIndex(Number(e.target.value))}
            >
              {results.map((r, i) => (
                <option key={r.strategy_version || i} value={i}>
                  {i === 0 ? "基线" : `变体 ${i}`} · {short(r.strategy_version)}
                </option>
              ))}
            </select>
          </label>
          {index > 0 && (
            <>
              <h4>相对基线发生变化的候选证券</h4>
              <Table
                rows={differences}
                columns={[
                  ["date", "信号日"],
                  [
                    "security_id",
                    "证券",
                    (v) =>
                      v ? (
                        <button
                          className="table-link"
                          onClick={() => setSecurity(v)}
                        >
                          {v}
                        </button>
                      ) : (
                        "—"
                      ),
                  ],
                  ["change", "差异"],
                ]}
                empty="已保存的候选集合没有差异；排序、数量、退出与执行差异仍须核对各自记录。"
              />
            </>
          )}
        </>
      )}
      {result.metrics && <Metrics result={result} />}
      <AccountChart result={result} />
      <Diagnostics result={result} onSecurity={setSecurity} />
      {array(result.strategy_factor_diagnostics).map((layer) => (
        <details
          key={`${layer.layer_index}-${layer.factor_version}`}
          className="v04-json"
        >
          <summary>
            策略内因子第 {layer.layer_index + 1} 层：
            {array(layer.uses).join("、")} · {short(layer.factor_version)}
          </summary>
          <p className="v04-note">{layer.interpretation}</p>
          <h4>基础命中范围</h4>
          <Diagnostics
            result={{
              rows: layer.rows,
              diagnostics: layer.base_hit_diagnostics,
            }}
            onSecurity={setSecurity}
          />
          <h4>本层保留范围</h4>
          <Diagnostics
            result={{
              rows: array(layer.rows).filter((r) => r.retained_after_layer),
              diagnostics: layer.retained_diagnostics,
            }}
            onSecurity={setSecurity}
          />
        </details>
      ))}
      {daily.length > 0 && (
        <>
          <h3>逐日基础机会、最终候选与计划</h3>
          <details className="v04-json">
            <summary>打开全部日期的基础命中、候选与冻结指令数量</summary>
            <Table
              rows={daily}
              columns={[
                ["date", "信号日 T"],
                ["base", "基础命中"],
                ["candidates", "最终候选"],
                ["orders", "冻结指令"],
                ["status", "判断状态"],
                ["missing", "缺失原因"],
              ]}
            />
          </details>
        </>
      )}
      <PriceTrace
        report={report}
        result={result}
        selected={security}
        onSelect={setSecurity}
      />
    </div>
  );
}

const DAILY_TABLES = {
  base_hits: "基础命中",
  candidate_trace: "候选处理轨迹",
  candidates: "最终候选",
  universe_results: "范围与资格检查",
  exit_checks: "旧仓退出检查",
  position_management: "持仓调整",
  draft_orders: "发布前计划草案",
  orders: "已保存的冻结指令",
  excluded: "未纳入计划的原因",
  execution_outcomes: "后续执行核验",
  fills: "已保存成交",
};
const dailyReason = (value) =>
  ({
    buy_security_limit: "已达到本次新增证券名额",
    max_positions: "已达到持仓证券上限",
    no_budget: "预算不足",
    insufficient_cash: "现金不足",
    missing_market: "缺少核验行情",
  })[value] ||
  value ||
  "—";

export function V04DailyViews({ dailyId, onExport }) {
  const [record, setRecord] = useState(null),
    [error, setError] = useState(""),
    [message, setMessage] = useState("");
  const [table, setTable] = useState("candidates"),
    [filterSecurity, setFilterSecurity] = useState(""),
    [status, setStatus] = useState(""),
    [security, setSecurity] = useState("");
  const [exporting, setExporting] = useState(false);
  useEffect(() => {
    let live = true;
    setRecord(null);
    setError("");
    setMessage("");
    setFilterSecurity("");
    setStatus("");
    api(`/v04/daily/${encodeURIComponent(dailyId)}`)
      .then((value) => {
        if (live) setRecord(value);
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [dailyId]);
  const tables = record?.trace?.tables || {};
  const allRows = array(tables[table]);
  const ids = useMemo(
    () =>
      [
        ...new Set(
          Object.values(record?.trace?.tables || {}).flatMap((rows) =>
            array(rows)
              .map((row) => row.security_id)
              .filter(Boolean),
          ),
        ),
      ].sort(),
    [record],
  );
  const states = [
    ...new Set(
      allRows.map((row) => row.status || row.factor_status).filter(Boolean),
    ),
  ].sort();
  const rows = useMemo(
    () =>
      allRows.filter(
        (row) =>
          (!filterSecurity || row.security_id === filterSecurity) &&
          (!status || (row.status || row.factor_status) === status),
      ),
    [record, table, filterSecurity, status],
  );
  const result = useMemo(
    () =>
      record
        ? {
            strategy_version: record.evaluation?.strategy_version,
            daily: [{ date: record.date, evaluation: record.evaluation || {} }],
            fills: array(record.trace?.tables?.fills),
            rows: Object.values(record.trace?.tables || {}).flatMap(array),
          }
        : {},
    [record],
  );
  const securityCell = (value) =>
    value ? (
      <button className="table-link" onClick={() => setSecurity(value)}>
        {value}
      </button>
    ) : (
      "—"
    );
  const columns =
    table === "fills"
      ? [
          ["security_id", "证券 / 查看图表", securityCell],
          ["date", "成交日 E"],
          [
            "side",
            "方向",
            (v) => (v === "sell" ? "卖出" : v === "buy" ? "买入" : v),
          ],
          ["quantity", "成交股数"],
          ["open_price", "核验开盘价"],
          ["fill_price", "原价成交价"],
          ["notional", "成交金额"],
          ["fees", "费用原件"],
          ["order_id", "原指令", short],
          ["opening_record_id", "成交原件", short],
        ]
      : table === "execution_outcomes"
        ? [
            ["security_id", "证券 / 查看图表", securityCell],
            ["date", "执行日 E"],
            [
              "side",
              "方向",
              (v) => (v === "sell" ? "卖出" : v === "buy" ? "买入" : v),
            ],
            ["status", "核验状态", statusText],
            ["reason", "原因", dailyReason],
            ["order_id", "原指令", short],
            ["opening_record_id", "执行原件", short],
          ]
        : ["orders", "draft_orders"].includes(table)
          ? [
              ["security_id", "证券 / 查看图表", securityCell],
              ["signal_date", "信号日 T"],
              ["execute_date", "拟执行日 E"],
              [
                "side",
                "方向",
                (v) => (v === "sell" ? "卖出" : v === "buy" ? "买入" : v),
              ],
              ["quantity", "预先确定股数"],
              ["reference_close", "T日原始收盘"],
              ["reserve", "预留金额"],
              [
                "status",
                table === "orders" ? "冻结时状态" : "草案状态",
                statusText,
              ],
              ["reason", "依据", dailyReason],
              ["order_id", "指令编号", short],
            ]
          : [
              ["security_id", "证券 / 查看图表", securityCell],
              ["status", "记录状态", statusText],
              ["base_score", "基础值"],
              ["target_weight", "目标权重", pct],
              ["quantity", "股数"],
              ["reason", "原因", dailyReason],
              ["reasons", "触发依据"],
              ["unknown", "待核验事项"],
              ["lot_id", "持仓批次", short],
            ];
  const exportFile = async (all) => {
    setExporting(true);
    setError("");
    setMessage("");
    try {
      const query = new URLSearchParams({ table: all ? "all" : table });
      if (!all && filterSecurity) query.set("security_id", filterSecurity);
      if (!all && status) query.set("status", status);
      const count = await onExport(
        `/v04/daily/${encodeURIComponent(dailyId)}/export?${query}`,
        `${dailyId}${all ? ".json" : `-${table}.csv`}`,
      );
      setMessage(
        all
          ? "已导出每日原始记录及关联追溯。"
          : `已导出全部筛选行，共 ${count ?? "—"} 条；不受页面分页限制。`,
      );
    } catch (e) {
      setError(e.message);
    } finally {
      setExporting(false);
    }
  };
  return (
    <section className="v04-report-views">
      <h3>每日候选、冻结计划与成交追溯</h3>
      {error && (
        <p className="notice danger" role="alert">
          {error}
        </p>
      )}
      {message && (
        <p className="v04-note" role="status">
          {message}
        </p>
      )}
      {!record && !error && <p role="status">正在读取该日原件及相关成交…</p>}
      {record && (
        <>
          <p className="v04-note">
            账户 {record.account_id} · 信号日 {record.date} ·{" "}
            {record.trace.interpretation}
          </p>
          {record.review_required && (
            <p className="notice danger">
              该记录已有后续更正依据，需复核。导出保留更正编号，不覆盖原判断。
            </p>
          )}
          <div className="form-grid">
            <label className="field">
              <span>日常追溯表</span>
              <select
                value={table}
                onChange={(e) => {
                  setTable(e.target.value);
                  setStatus("");
                }}
              >
                {Object.entries(DAILY_TABLES).map(([value, name]) => (
                  <option key={value} value={value}>
                    {name}（{array(tables[value]).length}）
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>追溯证券筛选</span>
              <select
                value={filterSecurity}
                onChange={(e) => setFilterSecurity(e.target.value)}
              >
                <option value="">全部证券</option>
                {ids.map((sid) => (
                  <option key={sid} value={sid}>
                    {sid}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>追溯状态筛选</span>
              <select
                value={status}
                onChange={(e) => setStatus(e.target.value)}
              >
                <option value="">全部记录状态</option>
                {states.map((value) => (
                  <option key={value} value={value}>
                    {statusText(value)}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <p className="small muted">
            筛选后 {rows.length} / 原表 {allRows.length}{" "}
            行。冻结指令的状态是发布原件；当前成交情况查看“后续执行核验”和“已保存成交”。
          </p>
          <Table
            rows={rows}
            columns={columns}
            empty="当前筛选没有相应记录；没有成交原件不等于已经确认未成交。"
          />
          <div className="v04-actions">
            <button
              className="button secondary"
              disabled={exporting}
              onClick={() => exportFile(false)}
            >
              导出日常完整筛选表 CSV
            </button>
            <button
              className="button secondary"
              disabled={exporting}
              onClick={() => exportFile(true)}
            >
              导出每日完整追溯 JSON
            </button>
          </div>
          <details className="v04-json">
            <summary>当前筛选的完整字段与来源</summary>
            <pre>{JSON.stringify(rows, null, 2)}</pre>
          </details>
          <PriceTrace
            report={record}
            result={result}
            selected={security}
            onSelect={setSecurity}
          />
        </>
      )}
    </section>
  );
}

export function V04Correction({ report, onSaved }) {
  const [target, setTarget] = useState(report.id);
  const [scopeText, setScopeText] = useState("");
  const [form, setForm] = useState({
    reason: "",
    field: "",
    before: "",
    after: "",
    evidence: "",
  });
  const [impact, setImpact] = useState(null),
    [result, setResult] = useState(null);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  useEffect(() => {
    setTarget(report.id);
    setForm({ reason: "", field: "", before: "", after: "", evidence: "" });
    setImpact(null);
    setResult(null);
    setError("");
    setScopeText("");
  }, [report.id]);
  const references = [
    [report.id, "本次研究结果"],
    [report.dataset_id, "本次采用的数据版本"],
    [report.strategy_id, "本次采用的策略版本"],
  ].filter(([id]) => id);
  const act = async (fn) => {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <details className="v04-json">
      <summary>追踪修订影响并登记已确认的错误</summary>
      <p className="v04-note">
        只有确认原资料或规则错误时才登记。系统保留原记录，标出受影响的研究，并阻断由错误资料产生的相关未执行指令；已经发生的交易不会改写。修订后需另外研究与提交，不会自动补发。
      </p>
      {error && (
        <p className="notice danger" role="alert">
          {error}
        </p>
      )}
      {result && (
        <p className="notice success" role="status">
          纠错已保存，原记录保留。受影响研究需复核，相关未执行指令按保存结果处理。
        </p>
      )}
      <label className="field">
        <span>确定存在错误的记录</span>
        <select
          value={target}
          onChange={(e) => {
            setTarget(e.target.value);
            setImpact(null);
            setResult(null);
          }}
        >
          {references.map(([id, name]) => (
            <option key={id} value={id}>
              {name} · {short(id)}
            </option>
          ))}
        </select>
      </label>
      <button
        className="button secondary"
        disabled={busy || !target}
        onClick={() =>
          act(async () =>
            setImpact(
              await api(`/v04/impact?changed_id=${encodeURIComponent(target)}`),
            ),
          )
        }
      >
        先检查影响范围
      </button>
      {impact && (
        <>
          <p>
            按保存引用找到 {array(impact.affected_ids).length}{" "}
            个关联记录。关联意味着需要复核，不等于每条结果都已被证明错误。
          </p>
          <Table
            rows={array(impact.records)}
            columns={[
              ["id", "关联记录", short],
              ["kind", "记录类别"],
              ["account_id", "相关账户"],
              ["date", "业务日期"],
              ["status", "原状态", statusText],
            ]}
          />
          <details>
            <summary>完整影响记录</summary>
            <pre>{JSON.stringify(impact, null, 2)}</pre>
          </details>
        </>
      )}
      <div className="v04-grid">
        {[
          ["reason", "已确认的错误及原因"],
          ["field", "哪一项资料或规则有误"],
          ["before", "原值或原说明"],
          ["after", "修正值或修正说明"],
          ["evidence", "核实依据、原文或来源位置"],
        ].map(([key, name]) => (
          <label className="field" key={key}>
            <span>{name}</span>
            <textarea
              rows={3}
              value={form[key]}
              onChange={(e) => setForm({ ...form, [key]: e.target.value })}
            />
          </label>
        ))}
      </div>
      <label className="field">
        <span>仅部分行情资料有误时的范围（可选 JSON）</span>
        <textarea
          className="code-editor"
          rows={3}
          value={scopeText}
          onChange={(e) => setScopeText(e.target.value)}
          placeholder={
            '{"security_ids":["证券身份"],"dates":["2026-02-03"],"fields":["close"]}'
          }
        />
        <small>
          留空表示已确认整个所选记录有误。只涉及局部行情时，应明确证券、日期与字段；原值和修正值仅保存为证据，不会自动替换原资料。
        </small>
      </label>
      <button
        className="button secondary"
        disabled={busy || !impact || Object.values(form).some((v) => !v.trim())}
        onClick={() =>
          act(async () => {
            const scope = scopeText.trim() ? JSON.parse(scopeText) : null;
            if (
              scope !== null &&
              (typeof scope !== "object" || Array.isArray(scope))
            )
              throw new Error("局部资料范围须为 JSON 对象。");
            const saved = await api("/v04/corrections", {
              affected_ids: [target],
              order_ids: [],
              reason: form.reason,
              evidence: { source_note: form.evidence },
              differences: [
                { field: form.field, before: form.before, after: form.after },
              ],
              ...(scope ? { scope } : {}),
            });
            setResult(saved);
            await onSaved?.();
          })
        }
      >
        记录确定错误并阻断相关未执行指令
      </button>
      {result && (
        <details>
          <summary>纠错与实际处理结果</summary>
          <pre>{JSON.stringify(result, null, 2)}</pre>
        </details>
      )}
    </details>
  );
}

export function V04Conclusion({ runId, records, onSaved }) {
  const [value, setValue] = useState({
    conclusion: "",
    supporting_evidence: "",
    opposing_evidence: "",
    limitations: "",
    decision: "continue",
  });
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [message, setMessage] = useState("");
  useEffect(() => {
    setValue({
      conclusion: "",
      supporting_evidence: "",
      opposing_evidence: "",
      limitations: "",
      decision: "continue",
    });
    setError("");
    setMessage("");
  }, [runId]);
  const save = async () => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const payload = { ...value };
      for (const key of [
        "supporting_evidence",
        "opposing_evidence",
        "limitations",
      ])
        payload[key] = value[key]
          .split("\n")
          .map((s) => s.trim())
          .filter(Boolean);
      await api(`/v04/runs/${encodeURIComponent(runId)}/conclusion`, payload);
      await onSaved();
      setMessage("结论已保存，原结论与已查看结果的记录保留；未自动启用策略。");
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="v04-conclusion-editor">
      <h3>记录本次研究的结论</h3>
      <p className="v04-note">
        已看过本次结果，这条结论会按事后评估记录。证据不足、没有改善或否定假设均可保存；“待验证候选”不等于已通过验证，也不会自动采用到账户。
      </p>
      {error && (
        <p className="notice danger" role="alert">
          {error}
        </p>
      )}
      {message && (
        <p className="notice success" role="status">
          {message}
        </p>
      )}
      <div className="v04-grid">
        {[
          ["conclusion", "结论与判断"],
          ["supporting_evidence", "支持证据（每行一条）"],
          ["opposing_evidence", "反证或不支持之处（每行一条）"],
          ["limitations", "数据与解释限制（每行一条）"],
        ].map(([key, name]) => (
          <label className="field" key={key}>
            <span>{name}</span>
            <textarea
              rows={3}
              value={value[key]}
              onChange={(e) => setValue({ ...value, [key]: e.target.value })}
            />
          </label>
        ))}
        <label className="field">
          <span>后续选择</span>
          <select
            value={value.decision}
            onChange={(e) => setValue({ ...value, decision: e.target.value })}
          >
            <option value="continue">继续研究，证据尚不足</option>
            <option value="reject">否定或不继续采用</option>
            <option value="candidate">保留为待验证候选</option>
          </select>
        </label>
      </div>
      <button
        className="button primary"
        disabled={
          busy ||
          ![
            value.conclusion,
            value.supporting_evidence,
            value.opposing_evidence,
            value.limitations,
          ].every((s) => s.trim())
        }
        onClick={save}
      >
        保存结论与反证
      </button>
      <details className="v04-json">
        <summary>这份研究的全部结论版本</summary>
        <pre>
          {JSON.stringify(
            array(records).filter((r) => r.run_id === runId),
            null,
            2,
          )}
        </pre>
      </details>
    </section>
  );
}
