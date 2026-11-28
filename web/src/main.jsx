import React, { useState, useEffect, useCallback, useRef, useId } from "react";
import { createRoot } from "react-dom/client";
import * as echarts from "echarts/core";
import { LineChart } from "echarts/charts";
import {
  GridComponent,
  TooltipComponent,
  LegendComponent,
  DataZoomComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import { api, openSession, downloadJSON, downloadStoredRun } from "./api";
import { detailTableLabels, validateDetailPage } from "./details.js";
import { singleFlight, pollAfterCompletion } from "./refresh.js";
import {
  researchObjectives,
  objectiveLabel,
  objectiveValue,
  adoptionLabel,
  criterionLabel,
  patchResearchProtocol,
} from "./research-display.js";
import { DataReview } from "./DataReview.jsx";
import { HistoricalData } from "./HistoricalData.jsx";
import { DailyDataPanel, DailyStrategyEditor } from "./DailyResearch.jsx";
import { V04Workbench } from "./V04Workbench.jsx";
import { DailyBacktests } from "./DailyBacktests.jsx";
import { dailyAccountParameters, closeCashTiming, openCashTiming } from "./daily-research.js";
import {
  AISettings,
  AIWorkbench,
  AIStoredResult,
  AISavedDrafts,
} from "./AIControls.jsx";
import {
  pages,
  statusLabels,
  evidenceLabels,
  isActive,
  isSuccessful,
  formatValue,
  formatTime,
  parseObject,
  parseArray,
  resultPayload,
  coverageText,
  rollingVariantLabel,
  seriesFromRun,
} from "./contracts";
import {
  GlossaryProvider,
  GlossaryButton,
  PageTerms,
  TermHelp,
  TermLabel,
  JsonFieldHelp,
} from "./Terminology.jsx";
import {
  resolveTerm,
  resolveField,
  statusTerms,
  issueTerms,
} from "./glossary.js";
import "./styles.css";

echarts.use([
  LineChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  DataZoomComponent,
  CanvasRenderer,
]);
const initialState = {
  strategies: [],
  snapshots: [],
  data_collections: [],
  evidence_packs: [],
  evidence_reviews: [],
  normalizations: [],
  runs: [],
  tasks: [],
  macro_versions: [],
  candidates: [],
  capabilities: {},
  settings: {},
};
const kindLabel = (value) =>
  ({
    backtest: "账户回测",
    research: "因子比较",
    rolling: "滚动研究",
    labels: "研究标签",
    macro_compare: "宏观四组",
    demo: "合成初始化",
    probe: "接口检测",
    sample: "代表样本",
    data_sample: "代表样本",
    data_collect: "原始数据采集",
    normalize: "数据规范化检查",
    historical_data_import: "历史资料版本导入",
    historical_data_assessment: "历史资料分项核验",
    evidence_import: "证据来源导入",
    export: "迁移导出",
    import: "迁移导入",
    daily: "每日研究",
    replay: "原输入复算",
    ai: "DeepSeek 手动请求",
    ai_credential: "DeepSeek 连接验证",
  })[value] ||
  value ||
  "未报告";
const short = (value) => {
  if (!value) return "尚未生成";
  const text = String(value);
  return text.length > 18 ? `${text.slice(0, 9)}…${text.slice(-6)}` : text;
};
const collectionStatus = (value) =>
  value === "completed" ? "completed_raw" : value;
function JSONText({ value, fieldContext }) {
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState("");
  return (
    <>
      <div className="json-actions">
        <JsonFieldHelp value={value} fieldContext={fieldContext} />
        <button
          type="button"
          className="button text"
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(
                JSON.stringify(value, null, 2),
              );
              setCopied(true);
              setCopyError("");
            } catch {
              setCopyError("未能自动复制，可在下方选中原始文本复制。");
            }
          }}
        >
          {copied ? "已复制完整 JSON" : "复制完整 JSON"}
        </button>
      </div>
      {copyError && <p className="small muted">{copyError}</p>}
      <pre
        className="json-output"
        tabIndex={0}
        aria-label="可复制的完整原始 JSON"
      >
        {JSON.stringify(value, null, 2)}
      </pre>
    </>
  );
}
function Icon({ name, size = 20 }) {
  const paths = {
    overview: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
    code: "m8 5-6 7 6 7 M16 5l6 7-6 7 M14 3l-4 18",
    database:
      "M20 6c0 2-4 3-8 3S4 8 4 6s4-3 8-3 8 1 8 3z M4 6v6c0 2 4 3 8 3s8-1 8-3V6 M4 12v6c0 2 4 3 8 3s8-1 8-3v-6",
    play: "m8 4 12 8-12 8z",
    chart: "M3 3v18h18 M6 16l4-6 4 3 6-8",
    layers: "m12 3 10 5-10 5L2 8z M2 12l10 5 10-5 M2 16l10 5 10-5",
    globe:
      "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z M3 12h18 M12 3c5 5 5 13 0 18-5-5-5-13 0-18z",
    calendar: "M5 5h14v16H5z M8 2v6 M16 2v6 M5 10h14 M8 14h2 M14 14h2",
    settings: "M4 7h16 M4 17h16 M9 4v6 M15 14v6",
    arrow: "M5 12h14 M13 6l6 6-6 6",
    check: "m5 12 4 4L19 6",
    plus: "M12 5v14 M5 12h14",
    refresh: "M20 9a8 8 0 1 0 0 7 M20 3v6h-6",
    close: "m6 6 12 12 M6 18 18 6",
    download: "M12 3v12 M7 10l5 5 5-5 M4 16v5h16v-5",
    warning: "m12 3 10 18H2z M12 9v5 M12 17v1",
    folder: "M3 5h7l2 3h9v12H3z",
  };
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.65"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={paths[name] || paths.chart} />
    </svg>
  );
}
function Badge({ status, evidence, children }) {
  const value = evidence || status;
  const tone =
    value === "verified" || isSuccessful(value) || value === "available"
      ? "green"
      : ["failed", "blocked", "unavailable", "permission_denied"].includes(
            value,
          )
        ? "red"
        : isActive(value)
          ? "blue"
          : "amber";
  const label =
    children ||
    evidenceLabels[value] ||
    statusLabels[value] ||
    value ||
    "未核验";
  return (
    <span className={`badge ${tone}`}>
      {label}
      <TermHelp
        label={typeof label === "string" ? label : undefined}
        termId={resolveTerm(label) || statusTerms[value] || "status"}
      />
    </span>
  );
}
function Button({ children, kind = "primary", icon, ...props }) {
  return (
    <button className={`button ${kind}`} {...props}>
      {icon && <Icon name={icon} size={16} />}
      <span>{children}</span>
    </button>
  );
}
function Empty({ title, children, action, icon = "folder" }) {
  return (
    <div className="empty">
      <span className="empty-icon">
        <Icon name={icon} size={27} />
      </span>
      <h3>{title}</h3>
      <p>{children}</p>
      {action}
    </div>
  );
}
function Panel({ title, eyebrow, children, aside, className = "" }) {
  return (
    <section className={`panel ${className}`}>
      <div className="panel-head">
        <div>
          {eyebrow && <span className="eyebrow">{eyebrow}</span>}
          <h2>
            <TermLabel>{title}</TermLabel>
          </h2>
        </div>
        {aside}
      </div>
      {children}
    </section>
  );
}
function Field({ label, hint, children, wide, termId }) {
  const autoId = useId();
  const control = React.isValidElement(children) ? children : null;
  const id = control?.props.id || autoId;
  const json =
    typeof label === "string" &&
    label.includes("JSON") &&
    control?.type === "textarea";
  return (
    <div className={`field ${wide ? "wide" : ""}`}>
      <div className="field-caption">
        <label htmlFor={id}>{label}</label>
        <TermHelp label={label} termId={termId} />
      </div>
      {control ? React.cloneElement(control, { id }) : children}
      {hint && <small>{hint}</small>}
      {json && <JsonFieldHelp text={control.props.value} />}
    </div>
  );
}
function Help({ children, danger = false }) {
  return (
    <div className={`help ${danger ? "danger" : ""}`}>
      <Icon name="warning" size={17} />
      <div>
        {children}
        {danger && <TermHelp termId="failure" label="错误与缺失原因" />}
      </div>
    </div>
  );
}
function Detail({ title = "查看完整记录", value, fieldContext }) {
  return (
    <details className="details">
      <summary>{title}</summary>
      <JSONText value={value} fieldContext={fieldContext} />
    </details>
  );
}
function Table({ rows, columns, empty = "暂无记录", pageSize = 40 }) {
  const [limit, setLimit] = useState(pageSize);
  if (!rows?.length) return <p className="table-empty">{empty}</p>;
  return (
    <>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              {columns.map((col, ci) => (
                <th key={`${col.key}-${ci}`}>
                  <TermLabel termId={col.termId}>{col.label}</TermLabel>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.slice(0, limit).map((row, i) => (
              <tr key={row.id || `${i}`}>
                {columns.map((col, ci) => (
                  <td key={`${col.key}-${ci}`}>
                    {col.render
                      ? col.render(row[col.key], row)
                      : row[col.key] === null || row[col.key] === undefined
                        ? "—"
                        : typeof row[col.key] === "object"
                          ? JSON.stringify(row[col.key])
                          : String(row[col.key])}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > limit && (
        <div className="table-more">
          <span>
            显示 {limit} / {rows.length} 条
          </span>
          <Button kind="text" onClick={() => setLimit((x) => x + 100)}>
            再显示 100 条
          </Button>
        </div>
      )}
    </>
  );
}
function DynamicTable({ rows, empty, pageSize }) {
  if (!Array.isArray(rows)) return <Detail value={rows} />;
  const labels = {
    date: "日期",
    security_id: "证券身份",
    side: "方向",
    quantity: "股数",
    price: "价格",
    amount: "金额",
    cash: "现金",
    cash_after: "事件后现金",
    equity: "账户权益",
    reason: "原因",
    status: "状态",
    fee: "费用",
    commission: "佣金",
    stamp_tax: "印花税",
    transfer_fee: "过户费",
    available: "可卖股数",
    value: "数值",
    start_date: "开始",
    end_date: "结束",
    name: "名称",
    period: "时期",
    evidence: "证据",
    candidate: "候选",
    p_value: "单侧 p 值",
    adjusted_p_value: "校正 p 值",
    significant: "是否显著",
    kind: "事件类型",
    market_value: "持仓市值",
    positions: "持有股份",
    receivables: "应收权益",
    record_quantity: "登记旧股数量",
    retained_shares: "保留股份",
    additional_shares: "追加股份",
    target_security_id: "换股目标证券",
    carried_cost: "延续原始成本",
    pending_share_valuation: "待到股份估值",
    corporate_trade_cycles: "换股持仓周期",
    sellable: "可卖股份",
    order_id: "订单编号",
    fill_id: "成交编号",
    signal_date: "信号日期",
    execution_date: "执行日期",
    budget: "冻结预算",
    gross: "成交额",
    net: "净额",
    fees: "税费",
    slippage: "滑点",
    slippage_cost: "滑点成本",
    accepted: "请求被接受",
    rows: "返回行数",
    duration_ms: "耗时（毫秒）",
  };
  const keys = [...new Set(rows.flatMap((row) => Object.keys(row)))];
  return (
    <Table
      rows={rows}
      empty={empty}
      pageSize={pageSize}
      columns={keys.map((key) => ({
        key,
        label: labels[key] || key,
        termId: resolveTerm(labels[key] || key) || resolveField(key),
        render: (value) =>
          key === "reason" && typeof value === "string" && value ? (
            <IssueText value={value} />
          ) : typeof value === "object" && value !== null ? (
            JSON.stringify(value)
          ) : value === null || value === undefined ? (
            "—"
          ) : (
            String(value)
          ),
      }))}
    />
  );
}
function PagedDetailTable({
  result,
  table,
  columns,
  empty = "此表没有明细。",
}) {
  const refs = result?.detail_refs;
  if (refs?.tables?.[table])
    return (
      <RemoteDetailTable
        key={`${refs.detail_id}:${table}`}
        refs={refs}
        table={table}
        columns={columns}
      />
    );
  const rows = table === "labels" ? result?.rows || [] : result?.[table] || [];
  return columns ? (
    <Table rows={rows} columns={columns} empty={empty} />
  ) : (
    <DynamicTable rows={rows} empty={empty} />
  );
}
function RemoteDetailTable({ refs, table, columns }) {
  const limit = 100;
  const total = refs.tables[table].rows;
  const [offset, setOffset] = useState(0);
  const [retry, setRetry] = useState(0);
  const [page, setPage] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let current = true;
    setLoading(true);
    setPage(null);
    setError("");
    api(
      `/research-details/${encodeURIComponent(refs.detail_id)}/${encodeURIComponent(table)}?offset=${offset}&limit=${limit}`,
    )
      .then((value) => {
        if (current)
          setPage(
            validateDetailPage(value, {
              detailId: refs.detail_id,
              table,
              offset,
              limit,
              total,
            }),
          );
      })
      .catch((failure) => {
        if (current) setError(failure.message);
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [refs.detail_id, table, offset, total, retry]);
  return (
    <div className="detail-reader" aria-busy={loading}>
      <p className="small muted">
        <TermLabel termId="detail_store">分块保存的完整明细</TermLabel> · 共{" "}
        {total} 行；仅载入当前页，每页最多 100
        行。原始行没有删除，工作区导出包含全部分片。
      </p>
      {error && <Help danger>{error}</Help>}
      {loading && <p role="status">正在核验并读取此页…</p>}
      {page &&
        (columns ? (
          <Table
            key={offset}
            rows={page.rows}
            columns={columns}
            pageSize={limit}
          />
        ) : (
          <DynamicTable key={offset} rows={page.rows} pageSize={limit} />
        ))}
      <div className="form-footer">
        <span className="small muted">
          {page
            ? `已显示 ${offset + 1}–${offset + page.rows.length} / ${total} 行`
            : "本页尚未载入"}
        </span>
        <div className="actions">
          <Button
            kind="secondary"
            disabled={loading || offset === 0}
            onClick={() => setOffset(0)}
          >
            首页
          </Button>
          <Button
            kind="secondary"
            disabled={loading || offset === 0}
            onClick={() => setOffset(Math.max(0, offset - limit))}
          >
            上一页
          </Button>
          <Button
            kind="secondary"
            disabled={loading || offset + limit >= total}
            onClick={() => setOffset(offset + limit)}
          >
            下一页
          </Button>
          <Button
            kind="secondary"
            disabled={loading || offset + limit >= total}
            onClick={() => setOffset(Math.floor((total - 1) / limit) * limit)}
          >
            末页
          </Button>
          {error && (
            <Button
              kind="secondary"
              disabled={loading}
              onClick={() => setRetry((value) => value + 1)}
            >
              重读此页
            </Button>
          )}
          {page && (
            <Button
              kind="text"
              onClick={() =>
                downloadJSON(`${refs.detail_id}-${table}-${offset}.json`, page)
              }
            >
              导出此页 JSON
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}
function DetailBrowser({ result }) {
  const [table, setTable] = useState("");
  const tables = Object.keys(result?.detail_refs?.tables || {});
  if (!tables.length) return null;
  return (
    <div className="collection-detail">
      <Field label="按需查看完整明细表">
        <select
          value={table}
          onChange={(event) => setTable(event.target.value)}
        >
          <option value="">选择明细表后再读取</option>
          {tables.map((name) => (
            <option key={name} value={name}>
              {detailTableLabels[name] || name} ·{" "}
              {result.detail_refs.tables[name].rows} 行
            </option>
          ))}
        </select>
      </Field>
      {table && <PagedDetailTable result={result} table={table} />}
    </div>
  );
}
function Metric({ label, value, sub, tone, termId }) {
  return (
    <div className="metric">
      <TermLabel termId={termId}>{label}</TermLabel>
      <strong className={tone}>{value}</strong>
      {sub && <small>{sub}</small>}
    </div>
  );
}
function Curve({ run }) {
  const target = useRef(null);
  const series = seriesFromRun(run);
  const hasData = series.strategy.some((value) => value !== null);
  useEffect(() => {
    if (!target.current || !hasData) return;
    const chart = echarts.init(target.current);
    chart.setOption({
      animation: false,
      color: ["#177864", "#8a99ab", "#c89843"],
      grid: { top: 50, left: 55, right: 28, bottom: 60 },
      tooltip: {
        trigger: "axis",
        valueFormatter: (value) =>
          value === null ? "不可计算" : Number(value).toFixed(4),
      },
      legend: {
        top: 4,
        right: 20,
        icon: "roundRect",
        itemWidth: 16,
        itemHeight: 3,
        textStyle: { color: "#697574" },
      },
      xAxis: {
        type: "category",
        data: series.dates,
        boundaryGap: false,
        axisLabel: { color: "#86918e" },
        axisLine: { lineStyle: { color: "#e1e8e4" } },
        axisTick: { show: false },
      },
      yAxis: {
        type: "value",
        scale: true,
        axisLabel: { color: "#86918e" },
        splitLine: { lineStyle: { color: "#edf1ee", type: "dashed" } },
      },
      dataZoom: [
        { type: "inside" },
        {
          type: "slider",
          height: 16,
          bottom: 8,
          borderColor: "transparent",
          fillerColor: "rgba(23,120,100,.09)",
          handleStyle: { color: "#177864" },
        },
      ],
      series: [
        {
          name: "策略净值",
          type: "line",
          showSymbol: false,
          data: series.strategy,
          lineStyle: { width: 2.4 },
          areaStyle: {
            color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: "rgba(23,120,100,.12)" },
              { offset: 1, color: "rgba(23,120,100,0)" },
            ]),
          },
        },
        {
          name: "基准净值",
          type: "line",
          showSymbol: false,
          data: series.benchmark,
          lineStyle: { width: 1.7, type: "dashed" },
        },
      ],
    });
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(target.current);
    return () => {
      observer.disconnect();
      chart.dispose();
    };
  }, [run, hasData]);
  if (!hasData)
    return (
      <Empty title="尚无可展示的净值曲线">
        需要后端返回完整净值序列；未报告的数据不会由页面补算。
      </Empty>
    );
  return (
    <div
      className="curve"
      ref={target}
      role="img"
      aria-label="策略与基准累计净值折线图。完整数据见账本与导出。"
    />
  );
}

function App() {
  const [state, setState] = useState(initialState);
  const [page, setPage] = useState(() => new URLSearchParams(window.location.search).get("page") === "daily-backtests" ? "daily-backtests" : "v04");
  const [loading, setLoading] = useState(true);
  const [connected, setConnected] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [selectedRun, setSelectedRun] = useState(null);
  const [task, setTask] = useState(null);
  const [refresh] = useState(() =>
    singleFlight(async () => {
      const next = await api("/state");
      setState({ ...initialState, ...next });
      setConnected(true);
    }),
  );
  const start = useCallback(async () => {
    setLoading(true);
    try {
      await openSession();
      await refresh();
      setError("");
    } catch (e) {
      setError(e.message);
      setConnected(false);
    } finally {
      setLoading(false);
    }
  }, [refresh]);
  useEffect(() => {
    start();
  }, [start]);
  useEffect(() => {
    if (!connected) return;
    return pollAfterCompletion(refresh, 4000, (e) => {
      setError(e.message);
      setConnected(false);
    });
  }, [connected, refresh]);
  useEffect(() => {
    if (!task || !isActive(task.status)) return;
    let alive = true;
    const timer = setInterval(
      () =>
        api(`/tasks/${encodeURIComponent(task.id)}`)
          .then((value) => {
            if (alive) setTask(value);
          })
          .catch((error) => {
            if (alive) setError(error.message);
          }),
      1500,
    );
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [task?.id, task?.status]);
  const act = async (action, success) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await action();
      if (success)
        setNotice(typeof success === "function" ? success(result) : success);
      await refresh();
      return result;
    } catch (e) {
      setError(e.message);
      return null;
    } finally {
      setBusy(false);
    }
  };
  const post = (path, body, message = "已保存。") =>
    act(() => api(path, body), message);
  const enqueue = (path, body) =>
    post(path, body, (value) =>
      value.task_id
        ? `任务已入队 · ${short(value.task_id)}。执行结果以任务记录为准。`
        : "请求已接受，处理结果见任务记录。",
    );
  const viewRun = async (id) => {
    const run = await act(() => api(`/runs/${encodeURIComponent(id)}`));
    if (run) {
      setSelectedRun(run);
      setPage("results");
    }
  };
  const viewTask = async (id) => {
    const result = await act(() => api(`/tasks/${encodeURIComponent(id)}`));
    if (result) setTask(result);
  };
  const demo = () => enqueue("/demo", {});
  const title = pages.find((x) => x[0] === page)?.[1];
  const shared = {
    state,
    busy,
    post,
    enqueue,
    act,
    demo,
    setPage,
    viewRun,
    viewTask,
  };
  const active = state.tasks.filter((t) => isActive(t.status));
  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a
          href="#"
          className="brand"
          onClick={(e) => {
            e.preventDefault();
            setPage("home");
          }}
        >
          <span className="brand-mark">
            <i />
            <i />
            <i />
          </span>
          <span>
            <b>知衡</b>
            <small>LOCAL QUANT LAB</small>
          </span>
        </a>
        <div className="workspace-tag">
          <span className="dot" />
          个人研究工作区<span>LOCAL</span>
        </div>
        <nav aria-label="工作台导航">
          {pages.filter(([id]) => state.environment?.mode !== "daily_research" || id === "daily-backtests").map(([id, label, icon], i) => (
            <React.Fragment key={id}>
              {(i === 0 || i === 5 || i === 8) && (
                <div className="nav-label">
                  {i === 0
                    ? "研究工作区"
                    : i === 5
                      ? "证据与探索"
                      : "工作区管理"}
                </div>
              )}
              <button
                className={`nav-item ${page === id ? "active" : ""}`}
                aria-label={label}
                aria-current={page === id ? "page" : undefined}
                onClick={() => {
                  setPage(id);
                  setError("");
                }}
              >
                <Icon name={icon} />
                <span>{label}</span>
                {id === "daily" && active.length > 0 && (
                  <em>{active.length}</em>
                )}
              </button>
            </React.Fragment>
          ))}
        </nav>
        <div className="sidebar-footer">
          <div className="local-icon">
            <Icon name="database" />
          </div>
          <div>
            <b>本机研究 · 明确外发</b>
            <small>AI 仅按预览手动发送</small>
          </div>
        </div>
      </aside>
      <div className="main-shell">
        <header className="topbar">
          <div className="breadcrumb">
            研究工作区 <span>/</span> <strong>{title}</strong>
          </div>
          <div className="top-status">
            <span className={`dot ${connected ? "" : "offline"}`} />
            {connected ? "本地服务已连接" : "本地服务未连接"}
            <span className="separator" />
            <span>北京时间</span>
            <GlossaryButton page={page} />
            <button
              className="icon-button"
              aria-label="刷新工作区"
              disabled={loading || busy}
              onClick={() => (connected ? act(refresh) : start())}
            >
              <Icon name="refresh" size={17} />
            </button>
          </div>
        </header>
        <main>
          <PageTerms page={page} />
          {error && (
            <div role="alert" className="message error">
              <Icon name="warning" />
              <div>
                <b>操作尚未完成</b>
                <p>
                  {error}
                  <TermHelp termId="failure" />
                </p>
                {!connected && (
                  <Button kind="secondary" onClick={start}>
                    重新连接
                  </Button>
                )}
              </div>
              <button
                className="icon-button"
                aria-label="关闭错误提示"
                onClick={() => setError("")}
              >
                <Icon name="close" size={16} />
              </button>
            </div>
          )}
          {notice && (
            <div role="status" className="message success">
              <Icon name="check" />
              <div>{notice}</div>
              <button
                className="icon-button"
                aria-label="关闭消息"
                onClick={() => setNotice("")}
              >
                <Icon name="close" size={16} />
              </button>
            </div>
          )}
          {loading ? (
            <div className="loading">
              <span className="spinner" />
              正在打开本地研究工作区…
            </div>
          ) : !connected ? (
            <Empty title="从本地应用建立安全会话" icon="settings">
              请通过应用启动器打开此工作台。地址中的一次性凭证会立即移除；页面不会保存
              Token。
            </Empty>
          ) : (
            <>
              {page === "home" && <Home {...shared} />}
              {page === "v04" && <V04Workbench {...shared} />}
              {page === "daily-backtests" && <DailyBacktests />}
              {page === "strategies" && <Strategies {...shared} />}
              {page === "data" && <DataPage {...shared} />}
              {page === "backtest" && <Backtest {...shared} />}
              {page === "results" && (
                <Results {...shared} selectedRun={selectedRun} />
              )}
              {page === "research" && <Research {...shared} />}
              {page === "macro" && <Macro {...shared} />}
              {page === "daily" && <Daily {...shared} />}
              {page === "settings" && <Settings {...shared} />}
            </>
          )}
          <footer className="page-footer">
            <span>知衡 · 本地 A 股量化研究</span>
            <span>研究可信 · 可解释 · 可复现</span>
          </footer>
        </main>
      </div>
      {task && (
        <div className="modal-shade" onClick={() => setTask(null)}>
          <section
            className="modal"
            role="dialog"
            aria-modal="true"
            aria-label="任务记录"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="panel-head">
              <h2>任务记录</h2>
              <button
                className="icon-button"
                onClick={() => setTask(null)}
                aria-label="关闭任务记录"
              >
                <Icon name="close" />
              </button>
            </div>
            <Badge status={task.status} />
            <p>{task.message || "该任务未提供额外说明。"}</p>
            <TaskSummary task={task} />
            {task.kind === "ai" && (
              <AIStoredResult
                key={task.id}
                task={task}
                busy={busy}
                post={post}
              />
            )}
            {task.kind === "rolling" && (
              <RollingTaskTrials key={task.id} taskId={task.id} />
            )}
            <Detail
              title="完整任务记录与脱敏回执"
              value={task}
              fieldContext="task"
            />
            <div className="actions">
              <Button kind="secondary" onClick={() => viewTask(task.id)}>
                刷新此任务
              </Button>
              {isActive(task.status) && (
                <Button
                  kind="danger"
                  disabled={busy}
                  onClick={async () => {
                    await post(
                      `/tasks/${encodeURIComponent(task.id)}/cancel`,
                      {},
                      "取消请求已提交，最终状态以任务记录为准。",
                    );
                    await viewTask(task.id);
                  }}
                >
                  取消任务
                </Button>
              )}
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
const issueLabels = {
  EXPECTED_MARKET_ROWS_MISSING: "预期市场行情缺失",
  CALENDAR_UNVERIFIED: "交易日历未核验",
  BSE_CODE_EFFECTIVE_DATE_UNPROVEN: "北交换码生效日期未获证明",
  HISTORICAL_IDENTITY_UNVERIFIED: "历史证券身份未核验",
  HISTORICAL_RULES_UNVERIFIED: "历史交易制度未核验",
  CORPORATE_ACTION_COMPLETENESS_UNVERIFIED: "公司行为完整性未核验",
  UNIVERSE_COVERAGE_UNVERIFIED: "历史股票池覆盖未核验",
  SUSPENSION_COMPLETENESS_UNVERIFIED: "停复牌完整性未核验",
  NOT_A_BACKTEST_SNAPSHOT: "当前资料不具备账户回测资格",
  TIME_SERIES_ASSUMPTIONS_NOT_CONFIRMED: "尚未确认时间序列统计假设",
  INSUFFICIENT_OBSERVATIONS: "共同日期样本不足",
  DEGENERATE_DIFFERENCE: "候选与基线差异序列退化，无法有效检验",
  ACCOUNTING_NOT_VALIDATED: "账户闭合核验未通过",
  COMMON_DATES_INCOMPLETE: "基线和候选的日期不完整一致",
  RETROSPECTIVE_LABEL_IS_NOT_HISTORICAL_SIGNAL:
    "事后周期不能作为当时的交易信号",
  future_close_not_available: "期限尚未到达或未来收盘价尚不可见",
  delisted_before_label_end: "标签结束前已退市",
  entry_or_exit_price_row_missing: "开始或结束价格记录缺失",
  suspension_state_unknown: "停牌状态未知",
  entry_or_exit_suspended: "开始或结束时停牌",
  corporate_action_requires_total_return_contract:
    "窗口跨权益事件，尚无含权益收益口径",
  entry_or_exit_price_invalid: "开始或结束价格无效",
  zero_return_variance: "收益序列无波动，相关性不可计算",
  no_positive_target_intentions: "没有正权重目标意向，重合度不可计算",
  RAW_DATA_NOT_ACCOUNTING_VALIDATED: "原始资料尚未通过账户回测核验",
  HISTORICAL_UNIVERSE_NOT_CERTIFIED: "历史股票池尚未核验",
  COMPANY_ACTIONS_NOT_RECONCILED: "公司行为尚未完成对账",
  POINT_IN_TIME_RULES_NOT_CERTIFIED: "各历史时点的交易制度尚未核验",
  BSE_CODE_EFFECTIVE_DATES_NOT_CERTIFIED: "北交换码生效日期尚未核验",
  MISSING_BAR_NOT_SUSPENSION: "缺失行情不能直接视为停牌",
  risk_warning_buy_not_assumed_eligible:
    "研究计划未假设具备风险警示股票买入资格",
  delisting_buy_not_assumed_eligible: "研究计划未假设具备退市整理股票买入资格",
  investor_daily_buy_limit: "超过同一模拟投资者当天累计买入股数上限",
  ipo_opening_auction_not_modeled: "尚未实现该上市首日的开盘竞价成交规则",
  opening_suspended: "开盘时停牌，该日后续行情保留，开盘订单不成交",
  exchange_quantity_limit: "超过当日适用的单笔股数上限",
  quantity_rule: "股数不符合当日适用的整手或零股规则",
  prior_day_volume_cap: "超过按此前已知成交量确定的订单上限",
  not_sellable: "可卖股数不足，可能尚未满足到账或次日可卖条件",
  suspended: "开盘时停牌，订单未成交",
  not_listed: "当天不在证券有效上市区间",
  share_unit_changed_replan: "股份单位已变化，原订单取消后重新生成",
  non_positive_execution_price: "滑点后的代理成交价格无效",
  limit_up_no_queue_evidence: "达到或超过涨停价，缺少排队成交证据",
  limit_down_no_queue_evidence: "达到或低于跌停价，缺少排队成交证据",
  frozen_budget_insufficient: "成交所需资金超过前一日冻结预算",
  opening_cash_insufficient: "开盘可用资金不足，同批卖出款不用于买入",
  fee_cash_insufficient: "现金和卖出所得不足以支付费用",
};
function issueText(value) {
  if (typeof value === "string") return issueLabels[value] || value;
  const code = value?.code || value?.reason;
  return [
    issueLabels[code] || value?.message || code,
    value?.symbol || value?.exchange,
    value?.detail,
  ]
    .filter(Boolean)
    .join(" · ");
}
function IssueText({ value }) {
  const code = typeof value === "string" ? value : value?.code || value?.reason;
  return (
    <span>
      {issueText(value)}
      <TermHelp termId={issueTerms[code] || "failure"} label="查看此原因说明" />
    </span>
  );
}
function TaskSummary({ task }) {
  const result = task.result || {};
  return (
    <>
      {task.kind === "data_collect" && (
        <>
          {result.status && <Badge status={collectionStatus(result.status)} />}
          <Help>
            本任务仅采集真实原始资料。任务结束和原始请求完成均不代表数据已通过回测验收；检查点与继续入口在数据中心。
          </Help>
          <CollectionProgress progress={result.progress} />
        </>
      )}
      {result.evidence && (
        <div className="actions">
          <Badge evidence={result.evidence} />
          {result.quality && (
            <Badge status={result.quality.complete ? "completed" : "blocked"}>
              {result.quality.complete ? "当前检查完整" : "关键质量缺口"}
            </Badge>
          )}
        </div>
      )}
      {task.error && (
        <Help danger>
          {typeof task.error === "string"
            ? task.error
            : task.error.message || issueText(task.error)}
        </Help>
      )}
      {result.warning && <Help danger>{result.warning}</Help>}
      {result.reason && (
        <Help danger>{<IssueText value={result.reason} />}</Help>
      )}
      {result.scope && (
        <div className="record-grid">
          <div>
            <small>
              <TermLabel>实际日期范围</TermLabel>
            </small>
            <b>{coverageText(result.scope)}</b>
          </div>
          <div>
            <small>
              <TermLabel>实际请求证券</TermLabel>
            </small>
            <b>{result.scope.symbols?.join("、") || "未报告"}</b>
          </div>
        </div>
      )}
      {result.quality?.issues?.length > 0 && (
        <ul className="issues">
          {result.quality.issues.map((issue, i) => (
            <li key={i}>{<IssueText value={issue} />}</li>
          ))}
        </ul>
      )}
      {result.path && (
        <div className="result-path">
          <small>
            <TermLabel>本机结果位置</TermLabel>
          </small>
          <code>{result.path}</code>
        </div>
      )}
      {result.workspace_path && (
        <div className="result-path">
          <small>
            <TermLabel>导入的新工作区</TermLabel>
          </small>
          <code>{result.workspace_path}</code>
        </div>
      )}
      {result.coverage && task.kind === "data_sample" && (
        <Table
          rows={Object.entries(result.coverage).map(([symbol, entry]) => ({
            symbol,
            ...entry,
          }))}
          columns={[
            { key: "symbol", label: "请求证券" },
            { key: "daily_rows", label: "日线行数" },
            {
              key: "missing_daily_dates",
              label: "缺失日期",
              render: (v) => (v?.length ? v.join("、") : "当前回执未列出"),
            },
          ]}
        />
      )}
    </>
  );
}
function RollingTaskTrials({ taskId }) {
  const [trials, setTrials] = useState(null);
  const [selected, setSelected] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const read = async (path, update) => {
    setLoading(true);
    setError("");
    try {
      update(await api(path));
    } catch (failure) {
      setError(failure.message);
    } finally {
      setLoading(false);
    }
  };
  return (
    <div className="collection-resume">
      <h3>已保存的滚动子试验</h3>
      <p className="small muted">
        每次账户尝试单独保留。取消或中断整批后仍可检查已经落盘的结果；未完成家族不能由剩余试验替代。
      </p>
      <Button
        type="button"
        kind="secondary"
        disabled={loading}
        onClick={() =>
          read(`/tasks/${encodeURIComponent(taskId)}/trials`, (value) =>
            setTrials(value.trials || []),
          )
        }
      >
        {trials === null ? "读取已保存子试验" : "刷新已保存子试验"}
      </Button>
      {error && <Help danger>{error}</Help>}
      {trials !== null && (
        <Table
          rows={trials}
          empty="当前没有已保存的账户子试验；这不表示整个研究已完成。"
          columns={[
            {
              key: "id",
              label: "子试验",
              render: (value) => (
                <button
                  disabled={loading}
                  className="table-link mono"
                  onClick={() =>
                    read(`/trials/${encodeURIComponent(value)}`, setSelected)
                  }
                >
                  {short(value)}
                </button>
              ),
            },
            { key: "test_year", label: "外层年" },
            {
              key: "phase",
              label: "阶段",
              render: (value) =>
                value === "tune"
                  ? "调参"
                  : value === "test"
                    ? "外层测试"
                    : value,
            },
            { key: "candidate_id", label: "候选" },
            {
              key: "status",
              label: "状态",
              render: (value) => <Badge status={value} />,
            },
            {
              key: "result_saved",
              label: "账户结果",
              render: (value) => (value === true ? "已保存" : "尚未形成"),
            },
          ]}
        />
      )}
      {selected && (
        <div className="collection-detail">
          <h3>子试验完整证据</h3>
          <div className="actions">
            <Badge status={selected.attempt?.status || selected.status} />
            <Button
              kind="secondary"
              icon="download"
              onClick={() => downloadJSON(`${selected.id}.json`, selected)}
            >
              导出此子试验
            </Button>
          </div>
          <Detail title="账户结果、输入身份与账本" value={selected} />
          <DetailBrowser key={selected.id} result={selected.attempt?.result} />
        </div>
      )}
    </div>
  );
}
function Heading({ eyebrow, title, children, action }) {
  return (
    <div className="page-heading">
      <div>
        <span className="eyebrow">{eyebrow}</span>
        <h1>{title}</h1>
        <p>{children}</p>
      </div>
      {action}
    </div>
  );
}
function Home({ state, busy, demo, setPage, viewRun, viewTask }) {
  const latest = state.snapshots[0];
  const completed = state.runs.filter((r) => isSuccessful(r.status));
  return (
    <>
      <Heading
        eyebrow="RESEARCH OVERVIEW"
        title="每一个结论，都有依据。"
        action={
          <Button icon="plus" onClick={() => setPage("backtest")}>
            新建回测
          </Button>
        }
      >
        从策略想法到可复现的研究，先核对数据，再检验判断。
      </Heading>
      <div className="hero-panel">
        <div>
          <span className="hero-kicker">YOUR LOCAL RESEARCH LAB</span>
          <h2>
            {latest ? "研究从清楚的边界开始。" : "从第一个可复现的实验开始。"}
          </h2>
          <p>
            {latest
              ? `当前快照覆盖 ${coverageText(latest.coverage)}。每次运行保留独立版本与执行记录。`
              : "先初始化合成示例，走通策略、回测与账本流程，再连接真实数据并检查覆盖。"}
          </p>
          <div className="actions">
            <Button
              kind="dark"
              icon={latest ? "arrow" : "plus"}
              disabled={busy}
              onClick={latest ? () => setPage("data") : demo}
            >
              {latest ? "检查数据覆盖" : "初始化合成示例"}
            </Button>
            <span className="hero-note">合成示例不构成投资证据</span>
          </div>
        </div>
        <div className="hero-art" aria-hidden="true">
          <span className="art-label">EVIDENCE BEFORE CONCLUSIONS</span>
          <svg viewBox="0 0 300 130">
            <path
              d="M0 105H300M0 65H300M0 25H300"
              stroke="rgba(13,76,62,.09)"
              fill="none"
            />
            <path
              d="M5 108l30-8 25 4 30-35 28 9 24-17 28 11 30-34 28 9 31-26 31 8"
              fill="none"
              stroke="#237b62"
              strokeWidth="3"
            />
            <path
              d="M5 115l30-2 25-7 30-2 28-7 24 2 28-9 30 3 28-7 31-2 31-8"
              fill="none"
              stroke="#8cb4a6"
              strokeWidth="2"
              strokeDasharray="5 5"
            />
          </svg>
          <small>研究流程示意 · 非回测结果</small>
        </div>
      </div>
      <div className="metrics-grid">
        <Metric
          label="策略版本"
          value={state.strategies.length}
          sub="修订只增加版本"
        />
        <Metric
          label="数据快照"
          value={state.snapshots.length}
          sub={`${state.snapshots.filter((s) => s.evidence === "verified").length} 个已核验快照`}
        />
        <Metric
          label="完成运行"
          value={completed.length}
          sub={`${state.runs.length} 条全部运行记录`}
        />
        <Metric
          label="进行中的任务"
          value={state.tasks.filter((t) => isActive(t.status)).length}
          sub="独立 worker · 持久记录"
        />
      </div>
      <div className="two-columns">
        <Panel
          title="最近运行"
          eyebrow="EXPERIMENT LOG"
          aside={
            <Button kind="text" onClick={() => setPage("results")}>
              全部运行 <Icon name="arrow" size={15} />
            </Button>
          }
        >
          {state.runs.length ? (
            <Table
              rows={state.runs.slice(0, 5)}
              columns={[
                {
                  key: "id",
                  label: "运行",
                  render: (v, r) => (
                    <button className="table-link" onClick={() => viewRun(v)}>
                      {state.strategies.find((s) => s.id === r.strategy_id)
                        ?.name || short(v)}
                    </button>
                  ),
                },
                {
                  key: "status",
                  label: "状态",
                  render: (v) => <Badge status={v} />,
                },
                {
                  key: "created_at",
                  label: "时间",
                  render: (v) => <span className="small">{formatTime(v)}</span>,
                },
              ]}
            />
          ) : (
            <Empty title="还没有运行记录">
              创建策略与快照后，运行结果和失败原因都会保留在这里。
            </Empty>
          )}
        </Panel>
        <Panel title="研究前的三个检查" eyebrow="QUALITY GATES">
          <div className="gate-list">
            {[
              ["01", "数据是否完整", "核对实际证券、日期、制度与公司行为。"],
              ["02", "当时能否知道", "核对信号时点、公开时间与未来信息。"],
              ["03", "结论能否重现", "绑定策略、快照、参数与完整试验记录。"],
            ].map(([n, t, d]) => (
              <div key={n}>
                <span>{n}</span>
                <div>
                  <h3>{t}</h3>
                  <p>{d}</p>
                </div>
              </div>
            ))}
          </div>
        </Panel>
      </div>
      <Panel
        title="任务动态"
        aside={<span className="muted small">失败与未完成同样保留</span>}
      >
        <TaskTable tasks={state.tasks.slice(0, 6)} viewTask={viewTask} />
      </Panel>
    </>
  );
}
function TaskTable({ tasks, viewTask }) {
  return (
    <Table
      rows={tasks}
      empty="暂无任务。提交回测、数据检测或研究后，进度会显示在这里。"
      columns={[
        {
          key: "id",
          label: "任务",
          render: (v) => (
            <button className="table-link mono" onClick={() => viewTask(v)}>
              {short(v)}
            </button>
          ),
        },
        {
          key: "kind",
          label: "类型",
          render: (v, r) => kindLabel(r.run_kind || v),
        },
        { key: "status", label: "状态", render: (v) => <Badge status={v} /> },
        {
          key: "progress",
          label: "进度",
          render: (v, r) => (
            <div className="progress-cell">
              <span>
                {v === null || v === undefined
                  ? "未报告"
                  : `${Math.round(Number(v) <= 1 ? Number(v) * 100 : Number(v))}%`}
              </span>
              {r.message && <small>{r.message}</small>}
            </div>
          ),
        },
        { key: "created_at", label: "创建时间", render: formatTime },
      ]}
    />
  );
}

const defaultSpec = {
  strategy: {
    kind: "moving_average",
    lookback: 20,
    weights: { DEMO_SH: "0.30", DEMO_SZ: "0.30", DEMO_BJ: "0.30" },
    price_basis: "raw",
  },
};
const defaultPythonSource = `class MyStrategy:
    def __init__(self, parameters):
        self.security = parameters["security_id"]
        self.weight = parameters["weight"]

    def on_close(self, context):
        rows = context.history(self.security, 3)
        if len(rows) < 3 or rows[-1]["date"] != context.date:
            return TargetPortfolio(rebalance=False)
        previous_high = max(Decimal(row["close"]) for row in rows[:-1])
        desired = self.weight if Decimal(rows[-1]["close"]) > previous_high else "0"
        return TargetPortfolio({self.security: desired}, [self.security])

def create_strategy(parameters):
    return MyStrategy(parameters)
`;
const defaultPythonConfig = {
  price_basis: "raw",
  warmup: 3,
  history_window: 3,
  required_fields: ["close"],
  availability: "after_publication",
  universe: ["DEMO_SH"],
  parameters: { security_id: "DEMO_SH", weight: "0.5" },
};
function Strategies({ state, busy, post, viewTask }) {
  const [name, setName] = useState("我的均线策略");
  const [description, setDescription] = useState("");
  const [spec, setSpec] = useState(JSON.stringify(defaultSpec, null, 2));
  const [parent, setParent] = useState(null);
  const [mode, setMode] = useState("spec");
  const [source, setSource] = useState(defaultPythonSource);
  const [pythonConfig, setPythonConfig] = useState(
    JSON.stringify(defaultPythonConfig, null, 2),
  );
  const [trusted, setTrusted] = useState(false);
  const [localError, setLocalError] = useState("");
  const [draftId, setDraftId] = useState(null);
  const [draftConfirmed, setDraftConfirmed] = useState(false);
  const save = async (e) => {
    e.preventDefault();
    setLocalError("");
    try {
      let output;
      if (mode === "python") {
        if (!trusted)
          throw new Error(
            "运行 Python 策略前，请确认你已审阅并信任这段本地代码。",
          );
        output = {
          strategy: {
            ...parseObject(pythonConfig, "Python 策略声明"),
            kind: "python",
            source,
            trusted_code_ack: trusted,
          },
        };
      } else output = parseObject(spec, "策略规格");
      let confirmedDraftId = draftId;
      if (draftId) {
        if (!draftConfirmed)
          throw new Error("规格已修改，请重新核对并确认本次最终规则。");
        if (mode === "python")
          throw new Error(
            "中文草稿不能自动转成受信任代码，请使用独立的本地 Python 编辑流程。",
          );
        const revised = await post(
          `/strategy-drafts/${encodeURIComponent(draftId)}/resolve`,
          { spec: output, semantics_confirmed: true },
          null,
        );
        if (!revised) return;
        confirmedDraftId = revised.id;
      }
      await post(
        "/strategies",
        {
          name,
          description,
          spec: output,
          ...(parent ? { parent_id: parent } : {}),
          ...(confirmedDraftId
            ? { draft_id: confirmedDraftId, semantics_confirmed: true }
            : {}),
        },
        "新的策略版本已保存，历史版本保持可追溯。",
      );
    } catch (err) {
      setLocalError(err.message);
    }
  };
  const copy = (item) => {
    setName(item.name);
    setDescription(item.description || "");
    setSpec(JSON.stringify(item.spec, null, 2));
    setParent(item.id);
    setDraftId(null);
    setDraftConfirmed(false);
    const inner = item.spec.strategy || item.spec;
    if (inner.kind === "python") {
      setSource(inner.source || "");
      const {
        source: ignored,
        kind,
        trusted_code_ack,
        ...configuration
      } = inner;
      setPythonConfig(JSON.stringify(configuration, null, 2));
      setTrusted(false);
      setMode("python");
    } else setMode("spec");
  };
  const useDraft = (draft, text) => {
    setSpec(JSON.stringify(draft.suggested_spec, null, 2));
    setDraftId(draft.id);
    setDraftConfirmed(true);
    setDescription(text);
    setParent(null);
    setMode("spec");
    setLocalError("");
  };
  return (
    <>
      <Heading eyebrow="STRATEGY VERSIONS" title="把想法写成明确的规则。">
        冻结买入、退出、仓位与执行时点。每次保存都会生成一个新版本。
      </Heading>
      <DailyStrategyEditor state={state} busy={busy} post={post} ui={{ Panel, Field, Button, Help }} />
      <div className="editor-layout">
        <Panel
          title={parent ? "基于已有版本继续编辑" : "新建策略"}
          aside={
            parent && (
              <span className="mono muted small">源版本 {short(parent)}</span>
            )
          }
        >
          <div className="tabs" role="tablist" aria-label="策略输入方式">
            {[
              ["spec", "条件与规格"],
              ["chinese", "中文经验"],
              ["python", "Python 代码"],
            ].map(([id, label]) => (
              <button
                role="tab"
                key={id}
                type="button"
                aria-selected={mode === id}
                className={mode === id ? "selected" : ""}
                onClick={() => {
                  setMode(id);
                  if (id === "python") {
                    setDraftId(null);
                    setDraftConfirmed(false);
                  }
                  setLocalError("");
                }}
              >
                {label}
              </button>
            ))}
          </div>
          {mode === "chinese" ? (
            <ChineseDraft
              state={state}
              busy={busy}
              post={post}
              viewTask={viewTask}
              onUse={useDraft}
            />
          ) : (
            <form onSubmit={save}>
              <div className="form-grid">
                <Field label="策略名称">
                  <input
                    required
                    maxLength={100}
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                  />
                </Field>
                <Field label="执行模型">
                  <input readOnly value="T 日收盘决策 → T+1 开盘代理" />
                </Field>
                <Field label="中文经验与策略说明" wide>
                  <textarea
                    rows={3}
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                    placeholder="写下规则的经济含义、使用条件及不适用场景。"
                  />
                </Field>
                {mode === "python" ? (
                  <>
                    <Field
                      label="Python 源码"
                      hint="必须定义 create_strategy(parameters)，返回实现 on_close(context) 的对象。TargetPortfolio、FactorValue 与 Decimal 已提供。"
                      wide
                    >
                      <textarea
                        className="code-editor"
                        rows={19}
                        spellCheck={false}
                        value={source}
                        onChange={(e) => {
                          setSource(e.target.value);
                          setTrusted(false);
                        }}
                        required
                      />
                    </Field>
                    <Field
                      label="数据声明与参数（JSON）"
                      hint="声明股票池、预热期、历史窗口与字段。只允许应用中冻结的依赖。"
                      wide
                    >
                      <textarea
                        className="code-editor"
                        rows={13}
                        spellCheck={false}
                        value={pythonConfig}
                        onChange={(e) => {
                          setPythonConfig(e.target.value);
                          setTrusted(false);
                        }}
                        required
                      />
                    </Field>
                  </>
                ) : (
                  <Field
                    label="可执行策略规格（JSON）"
                    hint="weights 使用快照中的稳定证券身份。权重非负，合计不超过 1；未知值不能变成买入条件。"
                    wide
                  >
                    <textarea
                      className="code-editor"
                      rows={17}
                      spellCheck={false}
                      value={spec}
                      onChange={(e) => {
                        setSpec(e.target.value);
                        setDraftConfirmed(false);
                      }}
                      required
                    />
                  </Field>
                )}
              </div>
              {mode === "python" && (
                <>
                  <Help>
                    Python 策略是受信任本地代码，可以访问本机文件或网络。独立
                    worker
                    不构成安全沙箱。为可复现，不要读取当前时间、外部行情或未登记文件，随机数须冻结种子。
                  </Help>
                  <label className="checkbox assumption">
                    <input
                      type="checkbox"
                      checked={trusted}
                      onChange={(e) => setTrusted(e.target.checked)}
                    />
                    <span>
                      我已审阅并信任这段本地 Python
                      代码，确认它可以在当前工作区执行。
                    </span>
                  </label>
                </>
              )}
              {draftId && (
                <label className="checkbox assumption">
                  <input
                    type="checkbox"
                    checked={draftConfirmed}
                    onChange={(event) =>
                      setDraftConfirmed(event.target.checked)
                    }
                  />
                  <span>
                    我已核对当前最终规格；任何修改都需重新确认，并另存人工修订草稿。
                  </span>
                </label>
              )}
              {localError && <Help danger>{localError}</Help>}
              <div className="form-footer">
                <span className="muted small">只支持多头与现金</span>
                <Button
                  disabled={
                    busy ||
                    (mode === "python" && !trusted) ||
                    (Boolean(draftId) && !draftConfirmed)
                  }
                  icon="plus"
                  type="submit"
                >
                  保存新版本
                </Button>
              </div>
            </form>
          )}
        </Panel>
        <Panel
          title="策略版本库"
          eyebrow={`${state.strategies.length} VERSIONS`}
        >
          {state.strategies.length ? (
            <div className="version-list">
              {state.strategies.map((item) => (
                <button
                  key={item.id}
                  className={`version-item ${parent === item.id ? "selected" : ""}`}
                  onClick={() => copy(item)}
                >
                  <div>
                    <h3>{item.name}</h3>
                    <span className="mono">{short(item.id)}</span>
                  </div>
                  <p>{item.description || "尚无策略说明"}</p>
                  <small>{formatTime(item.created_at)}</small>
                  <span className="version-action">
                    载入为编辑草稿 <Icon name="arrow" size={14} />
                  </span>
                </button>
              ))}
            </div>
          ) : (
            <Empty title="尚无策略版本">
              初始化示例，或在左侧保存第一个策略。
            </Empty>
          )}
        </Panel>
      </div>
    </>
  );
}
function ChineseDraft({ state, busy, post, viewTask, onUse }) {
  const [channel, setChannel] = useState("local");
  return (
    <>
      <div className="tabs" role="tablist" aria-label="中文草稿生成方式">
        <button
          type="button"
          role="tab"
          aria-selected={channel === "local"}
          className={channel === "local" ? "selected" : ""}
          onClick={() => setChannel("local")}
        >
          本地模板（离线）
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={channel === "deepseek"}
          className={channel === "deepseek" ? "selected" : ""}
          onClick={() => setChannel("deepseek")}
        >
          DeepSeek 中文草稿
        </button>
      </div>
      {channel === "local" ? (
        <LocalChineseDraft busy={busy} post={post} onUse={onUse} />
      ) : (
        <>
          <AIWorkbench
            purpose="strategy_draft"
            state={state}
            busy={busy}
            post={post}
            viewTask={viewTask}
            onUse={onUse}
          />
          <AISavedDrafts state={state} busy={busy} post={post} onUse={onUse} />
        </>
      )}
    </>
  );
}
function LocalChineseDraft({ busy, post, onUse }) {
  const [text, setText] = useState("");
  const [template, setTemplate] = useState("unresolved");
  const [lookback, setLookback] = useState("20");
  const [weights, setWeights] = useState(
    '{"DEMO_SH":"0.30","DEMO_SZ":"0.30","DEMO_BJ":"0.30"}',
  );
  const [draft, setDraft] = useState(null);
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState("");
  const invalidate = () => {
    setDraft(null);
    setConfirmed(false);
  };
  const preview = async (e) => {
    e.preventDefault();
    setError("");
    setConfirmed(false);
    try {
      const result = await post(
        "/strategy-drafts",
        {
          text,
          template,
          lookback: Number(lookback),
          weights: parseObject(weights, "目标权重"),
        },
        "语义草稿已保存，请逐项核对条件与边界。",
      );
      if (result) setDraft(result);
    } catch (err) {
      setError(err.message);
    }
  };
  const unresolved = draft?.unresolved || [];
  return (
    <>
      <Help>
        使用明确选择的本地模板生成核对表，不调用付费
        AI。自由中文中尚未明确的含义保留为待确认项，不会自动变成交易规则。
      </Help>
      <form onSubmit={preview}>
        <Field label="中文经验原句">
          <textarea
            required
            rows={3}
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              invalidate();
            }}
            placeholder="例如：收盘价高于过去 20 日均线时持有，否则退出。"
          />
        </Field>
        <div className="form-grid">
          <Field label="明确采用的规则模板">
            <select
              value={template}
              onChange={(e) => {
                setTemplate(e.target.value);
                invalidate();
              }}
            >
              <option value="unresolved">只保存经验 · 语义尚待确认</option>
              <option value="moving_average">
                高于已知收盘均线持有，否则退出
              </option>
              <option value="buy_hold">首次建仓成功后持有，不再平衡</option>
            </select>
          </Field>
          <Field label="均线天数">
            <input
              type="number"
              required
              min="2"
              step="1"
              disabled={template !== "moving_average"}
              value={lookback}
              onChange={(e) => {
                setLookback(e.target.value);
                invalidate();
              }}
            />
          </Field>
          <Field
            label="证券身份与目标权重（JSON）"
            hint="这里的 DEMO 身份是合成数据；使用真实快照时必须替换。"
            wide
          >
            <textarea
              rows={4}
              className="code-editor"
              value={weights}
              onChange={(e) => {
                setWeights(e.target.value);
                invalidate();
              }}
              required
            />
          </Field>
        </div>
        {error && <Help danger>{error}</Help>}
        <Button type="submit" disabled={busy}>
          生成并保存核对草稿
        </Button>
      </form>
      {draft && (
        <div className="draft-preview">
          <h3>逐项核对规则</h3>
          {draft.preview && (
            <dl className="preview-list">
              {Object.entries(draft.preview).map(([key, value]) => (
                <div key={key}>
                  <dt>
                    {{
                      buy: "买入",
                      exit: "退出",
                      position: "仓位",
                      parameters: "参数",
                      timing: "信号与成交时点",
                      signal_time: "信号时点",
                      execution_time: "成交时点",
                      price_basis: "价格口径",
                      boundary_example: "边界样例",
                      positive_example: "正例",
                      negative_example: "反例",
                      boundary_examples: "边界样例",
                    }[key] || key}
                  </dt>
                  <dd>
                    {typeof value === "string" ? value : JSON.stringify(value)}
                  </dd>
                </div>
              ))}
            </dl>
          )}
          {unresolved.length > 0 ? (
            <Help danger>
              <b>还有 {unresolved.length} 项歧义，不能保存为可执行版本：</b>
              {unresolved.map((item, i) => (
                <p key={i}>
                  {typeof item === "string" ? item : JSON.stringify(item)}
                </p>
              ))}
            </Help>
          ) : (
            <>
              <label className="checkbox assumption">
                <input
                  type="checkbox"
                  checked={confirmed}
                  onChange={(e) => setConfirmed(e.target.checked)}
                />
                <span>
                  我已核对买入、退出、仓位、时点与样例，确认这些规则准确表达本次策略。
                </span>
              </label>
              <Button
                kind="secondary"
                type="button"
                disabled={!confirmed || !draft.suggested_spec}
                onClick={() => onUse(draft, text)}
              >
                载入为待保存策略
              </Button>
            </>
          )}
          <Detail title="草稿完整记录" value={draft} />
        </div>
      )}
    </>
  );
}
function DataPage({ state, busy, enqueue, demo, viewRun, post }) {
  const [selected, setSelected] = useState(null);
  return (
    <>
      <Heading
        eyebrow="DATA & PROVENANCE"
        title="先了解数据，再使用数据。"
        action={
          <Button
            icon="refresh"
            disabled={busy || state.workspace?.historical_data_mode}
            onClick={() => enqueue("/data/sample", {})}
          >
            验证真实代表样本
          </Button>
        }
      >
        凭据存在、连接成功、接口获准和数据完整，分别核验。
      </Heading>
      <Help>
        2012 年以来全 A
        股是建设目标。下方只展示已落地的实际覆盖；合成数据和不完整的真实样本不能代表全市场验收。
      </Help>
      {state.workspace?.historical_data_mode ? <Panel title="历史资料更新"><Help>本期联网更新使用已登记、限额和保留原件的更新流程。完成后在下方导入版本。旧样本采集与自动联网在此工作区停用，本地核验继续可用。</Help></Panel> : <CollectionPanel state={state} busy={busy} enqueue={enqueue} />}
      <HistoricalData state={state} busy={busy} enqueue={enqueue} ui={{ Panel, Field, Button, Help, Detail, Table }} />
      <DailyDataPanel state={state} busy={busy} enqueue={enqueue} ui={{ Panel, Field, Button, Help, Detail, DetailBrowser }} />
      <DataReview
        state={state}
        busy={busy}
        enqueue={enqueue}
        post={post}
        ui={{ Panel, Field, Table, Help, Button, Detail }}
      />
      <Panel
        title="不可变数据快照"
        aside={
          <Button kind="secondary" disabled={busy} onClick={demo}>
            初始化合成示例
          </Button>
        }
      >
        <Table
          rows={state.snapshots}
          empty="尚无快照。可先生成合成示例，或配置 Tushare 后验证真实样本。"
          columns={[
            {
              key: "id",
              label: "数据版本",
              render: (v, r) => (
                <button
                  className="table-link mono"
                  onClick={() => setSelected(r)}
                >
                  {short(v)}
                </button>
              ),
            },
            {
              key: "evidence",
              label: "证据等级",
              render: (v) => <Badge evidence={v} />,
            },
            { key: "coverage", label: "实际日期覆盖", render: coverageText },
            {
              key: "coverage",
              label: "证券 / 行数",
              render: (v) =>
                `${v?.securities ?? "未报告"} / ${v?.rows ?? "未报告"}`,
            },
            {
              key: "quality",
              label: "质量",
              render: (v) => (
                <Badge status={v?.complete ? "completed" : "blocked"}>
                  {v?.complete ? "已通过当前检查" : "存在缺口 / 待核验"}
                </Badge>
              ),
            },
          ]}
        />
      </Panel>
      {selected && (
        <Panel
          title="快照覆盖与缺口"
          aside={<span className="mono small">{selected.id}</span>}
        >
          <Badge evidence={selected.evidence} />
          {selected.daily_research && <Help>数据质量已自动核对；历史原始版本未完全验证。收盘资料用于当晚信号，次交易日开盘价代理成交；派息日收盘后转可用现金。具体未知项与假设已进入此数据版本。</Help>}
          <div className="record-grid">
            <div>
              <small>
                <TermLabel>实际日期</TermLabel>
              </small>
              <b>{coverageText(selected.coverage)}</b>
            </div>
            <div>
              <small>
                <TermLabel>检查状态</TermLabel>
              </small>
              <b>
                {selected.quality?.complete
                  ? "当前质量检查完整"
                  : "不能据此声明数据完整"}
              </b>
            </div>
          </div>
          {selected.quality?.issues?.length ? (
            <ul className="issues">
              {selected.quality.issues.map((issue, i) => (
                <li key={i}>{<IssueText value={issue} />}</li>
              ))}
            </ul>
          ) : (
            <p className="muted">
              此摘要未报告具体缺口。质量状态以完整记录为准。
            </p>
          )}
          <Detail value={selected} />
        </Panel>
      )}
      <LabelsPanel
        state={state}
        busy={busy}
        enqueue={enqueue}
        viewRun={viewRun}
      />
      <Panel title="数据使用约束">
        <div className="three-columns">
          <div className="guideline">
            <h3>身份与历史</h3>
            <p>
              上市、退市与换码按历史重建。缺行不能解释为停牌，也不能用今日名单替代历史股票池。
            </p>
          </div>
          <div className="guideline">
            <h3>价格与权益</h3>
            <p>
              未复权价格、复权因子及公司行为分别管理。未知权益事件阻断账户结论。
            </p>
          </div>
          <div className="guideline">
            <h3>时间与版本</h3>
            <p>
              公开时间、获取时间和数据版本分别保留。修订生成新快照，已完成运行不改写。
            </p>
          </div>
        </div>
      </Panel>
    </>
  );
}
function CollectionPanel({ state, busy, enqueue }) {
  const [start, setStart] = useState("2024-01-02");
  const [end, setEnd] = useState("2024-01-12");
  const [benchmarks, setBenchmarks] = useState("000300.SH");
  const [budget, setBudget] = useState(100);
  const [jobId, setJobId] = useState("");
  const [retryFailed, setRetryFailed] = useState(false);
  const [selected, setSelected] = useState(null);
  const [reading, setReading] = useState(false);
  const [readError, setReadError] = useState("");
  const readCollection = async (row) => {
    setSelected(null);
    setJobId(row.job_id || "");
    setReadError("");
    setReading(true);
    try {
      setSelected(await api(`/data/collections/${encodeURIComponent(row.id)}`));
    } catch (error) {
      setReadError(error.message);
    } finally {
      setReading(false);
    }
  };
  const jobs = [
    ...new Set(
      [
        ...state.data_collections.map((item) => item.job_id),
        ...state.tasks
          .filter((item) => item.kind === "data_collect")
          .map((item) => item.result?.job_id || item.payload?.job_id),
      ].filter(Boolean),
    ),
  ];
  return (
    <Panel title="可继续的真实原始数据采集" eyebrow="RAW DATA CHECKPOINTS">
      <Help>
        分批请求 Tushare
        并保存原始回执、文件和检查点。普通采集可按批续传；冻结个案始终遵守方案累计上限，遇限频或权限拒绝停止，导入工作区不能继续该个案采集。完成请求只表示原始资料已收集，仍须核验后才能用于账户回测。
      </Help>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          enqueue("/data/collect", {
            config: {
              start_date: start,
              end_date: end,
              benchmark_codes: benchmarks.split(/[\s,，]+/).filter(Boolean),
            },
            max_requests: Number(budget),
          });
        }}
      >
        <div className="form-grid">
          <Field label="采集开始日期">
            <input
              type="date"
              required
              value={start}
              max={end}
              onChange={(event) => setStart(event.target.value)}
            />
          </Field>
          <Field label="采集结束日期">
            <input
              type="date"
              required
              value={end}
              min={start}
              onChange={(event) => setEnd(event.target.value)}
            />
          </Field>
          <Field label="基准指数代码（逗号分隔）">
            <input
              required
              value={benchmarks}
              onChange={(event) => setBenchmarks(event.target.value)}
              placeholder="000300.SH"
            />
          </Field>
          <Field label="本批最多请求次数">
            <input
              type="number"
              required
              min="1"
              max="500"
              step="1"
              value={budget}
              onChange={(event) => setBudget(event.target.value)}
            />
          </Field>
        </div>
        <div className="form-footer">
          <span className="small muted">
            默认先取短区间；日期与请求预算均可修改。
          </span>
          <Button type="submit" disabled={busy}>
            建立采集计划并执行本批
          </Button>
        </div>
      </form>
      {jobs.length > 0 && (
        <form
          className="collection-resume"
          onSubmit={(event) => {
            event.preventDefault();
            enqueue("/data/collect", {
              job_id: jobId,
              max_requests: Number(budget),
              retry_failed: retryFailed,
            });
          }}
        >
          <h3>继续已有计划</h3>
          <Field label="要继续的采集计划">
            <select
              required
              value={jobId}
              onChange={(event) => {
                setJobId(event.target.value);
                setRetryFailed(false);
              }}
            >
              <option value="">选择计划，保留原始日期与范围</option>
              {jobs.map((id) => (
                <option key={id} value={id}>
                  {id}
                </option>
              ))}
            </select>
          </Field>
          <label className="checkbox">
            <input
              type="checkbox"
              checked={retryFailed}
              onChange={(event) => setRetryFailed(event.target.checked)}
            />
            <span>这次同时重新请求此前失败的块；默认只处理尚未完成的块。</span>
          </label>
          <div className="form-footer">
            <span className="small muted">
              沿用上方本批请求预算；不会修改既有计划。
            </span>
            <Button type="submit" kind="secondary" disabled={busy || !jobId}>
              继续所选采集计划
            </Button>
            <Button
              type="button"
              kind="secondary"
              disabled={busy || !jobId}
              onClick={() =>
                enqueue("/data/collect", { job_id: jobId, offline_seal: true })
              }
            >
              保存断点账目（不联网）
            </Button>
          </div>
        </form>
      )}
      <Table
        rows={state.data_collections}
        empty="尚无原始数据采集检查点。"
        columns={[
          {
            key: "id",
            label: "检查点版本",
            render: (value, row) => (
              <button
                className="table-link mono"
                disabled={reading}
                onClick={() => readCollection(row)}
              >
                {short(value)}
              </button>
            ),
          },
          {
            key: "status",
            label: "采集状态",
            render: (value) => <Badge status={collectionStatus(value)} />,
          },
          {
            key: "evidence",
            label: "证据等级",
            render: (value) => <Badge evidence={value || "real_unverified"} />,
          },
          { key: "coverage", label: "声明范围", render: coverageText },
          { key: "created_at", label: "保存时间", render: formatTime },
        ]}
      />
      {reading && (
        <p className="small muted">正在按需读取这个不可变检查点的完整证据…</p>
      )}
      {readError && <Help danger>{readError}</Help>}
      {selected && (
        <div className="collection-detail">
          <h3>检查点覆盖与缺口</h3>
          <Badge status={collectionStatus(selected.status)} />
          <Help>此检查点是原始数据集，不是已通过验收的回测快照。</Help>
          <CollectionProgress progress={selected.progress} />
          {selected.quality?.issues?.length > 0 && (
            <ul className="issues">
              {selected.quality.issues.map((issue, index) => (
                <li key={index}>{<IssueText value={issue} />}</li>
              ))}
            </ul>
          )}
          <Detail title="进度、文件来源与完整检查点" value={selected} />
        </div>
      )}
    </Panel>
  );
}
function CollectionProgress({ progress }) {
  if (!progress) return null;
  return (
    <div className="record-grid">
      <div>
        <small>
          <TermLabel>已完成请求块</TermLabel>
        </small>
        <b>{progress.completed ?? "未报告"}</b>
      </div>
      <div>
        <small>
          <TermLabel>待处理请求块</TermLabel>
        </small>
        <b>{progress.pending ?? "未报告"}</b>
      </div>
      <div>
        <small>
          <TermLabel>受阻请求块</TermLabel>
        </small>
        <b>{progress.blocked ?? "未报告"}</b>
      </div>
      <div>
        <small>
          <TermLabel>已保存请求回执</TermLabel>
        </small>
        <b>{progress.attempts ?? "未报告"}</b>
      </div>
    </div>
  );
}
function LabelsPanel({ state, busy, enqueue, viewRun }) {
  const [snapshotId, setSnapshotId] = useState(state.snapshots[0]?.id || "");
  const snapshot = state.snapshots.find((item) => item.id === snapshotId);
  const [dates, setDates] = useState({
    anchor_start: "",
    anchor_end: "",
    as_of: "",
  });
  useEffect(() => {
    const first = snapshot?.coverage?.start_date;
    const last = snapshot?.coverage?.end_date;
    if (!first || !last) return;
    const shortEnd = new Date(`${first}T00:00:00Z`);
    shortEnd.setUTCDate(shortEnd.getUTCDate() + 14);
    setDates({
      anchor_start: first,
      anchor_end: [shortEnd.toISOString().slice(0, 10), last].sort()[0],
      as_of: last,
    });
  }, [snapshotId]);
  return (
    <Panel title="逐日研究标签" eyebrow="OBSERVABLE PRICE LABELS">
      <Help>
        按每个观察日计算 T+1 开盘至 T+h 收盘的未复权价格收益，期限为 1 / 3 / 5 /
        7 / 10
        个交易日。不含税费，也不保证可成交；跨公司行为窗口、缺价与未成熟标签会分别记录，不能替代账户回测。
      </Help>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          enqueue("/labels", {
            snapshot_id: snapshotId,
            ...dates,
            horizons: [1, 3, 5, 7, 10],
          });
        }}
      >
        <div className="form-grid">
          <Field label="标签数据快照">
            <select
              required
              value={snapshotId}
              onChange={(event) => setSnapshotId(event.target.value)}
            >
              <option value="">选择完整快照</option>
              {state.snapshots.map((item) => (
                <option key={item.id} value={item.id}>
                  {short(item.id)} ·{" "}
                  {evidenceLabels[item.evidence] || item.evidence}
                </option>
              ))}
            </select>
          </Field>
          <Field label="标签可见截止日期">
            <input
              required
              type="date"
              min={snapshot?.coverage?.start_date}
              max={snapshot?.coverage?.end_date}
              value={dates.as_of}
              onChange={(event) =>
                setDates((value) => ({ ...value, as_of: event.target.value }))
              }
            />
          </Field>
          <Field label="观察日开始">
            <input
              required
              type="date"
              min={snapshot?.coverage?.start_date}
              max={dates.anchor_end || dates.as_of}
              value={dates.anchor_start}
              onChange={(event) =>
                setDates((value) => ({
                  ...value,
                  anchor_start: event.target.value,
                }))
              }
            />
          </Field>
          <Field label="观察日结束">
            <input
              required
              type="date"
              min={dates.anchor_start}
              max={dates.as_of}
              value={dates.anchor_end}
              onChange={(event) =>
                setDates((value) => ({
                  ...value,
                  anchor_end: event.target.value,
                }))
              }
            />
          </Field>
        </div>
        <div className="form-footer">
          <span className="small muted">
            默认两周区间。超过 10 万行会拒绝本次请求，不会截断结果。
          </span>
          <Button type="submit" disabled={busy || !snapshotId || !dates.as_of}>
            计算并保存标签
          </Button>
        </div>
      </form>
      <Table
        rows={state.runs.filter(
          (item) => (item.run_kind || item.kind) === "labels",
        )}
        empty="尚未保存标签报告。完成后可查看逐行结果与导出。"
        columns={[
          {
            key: "id",
            label: "标签报告",
            render: (value) => (
              <button
                className="table-link mono"
                onClick={() => viewRun(value)}
              >
                {short(value)}
              </button>
            ),
          },
          {
            key: "status",
            label: "状态",
            render: (value) => <Badge status={value} />,
          },
          { key: "created_at", label: "创建时间", render: formatTime },
        ]}
      />
    </Panel>
  );
}
function rightsChoiceFromJson(text, parent = null) {
  try {
    const value = JSON.parse(text);
    return (
      (parent ? value[parent] : value)?.corporate_action_policy?.rights_issue ||
      "block"
    );
  } catch {
    return "block";
  }
}
function RightsIssueAcknowledgment({ choice, checked, onChange }) {
  if (choice === "block") return null;
  return (
    <label className="checkbox assumption">
      <input
        type="checkbox"
        checked={checked}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span>
        已事先确认本次配股选择：
        {choice === "decline"
          ? "主动放弃权益"
          : choice === "subscribe_all_or_block"
            ? "全额认购，钱不够就停止"
            : "未支持的选项，请先修正 JSON"}
        。认购不会借用尚未成交卖单的未来回款。
      </span>
    </label>
  );
}
function Backtest({ state, busy, enqueue, setPage }) {
  const [strategyId, setStrategyId] = useState(state.strategies[0]?.id || "");
  const [snapshotId, setSnapshotId] = useState(state.snapshots[0]?.id || "");
  const [rightsConfirmed, setRightsConfirmed] = useState(false);
  const [params, setParams] = useState({
    initial_cash: "1000000",
    commission_rate: "0.0003",
    minimum_commission: "5",
    slippage_bps: "10",
    max_participation: "0.01",
    corporate_action_policy: { rights_issue: "block" },
    start_date: "",
    end_date: "",
  });
  const snapshot = state.snapshots.find((s) => s.id === snapshotId);
  useEffect(() => setRightsConfirmed(false), [strategyId, snapshotId]);
  useEffect(() => {
    if (snapshot?.daily_research) {
      const strategySpec = state.strategies.find((s) => s.id === strategyId)?.spec || {};
      setParams(dailyAccountParameters(snapshot.daily_research, strategySpec));
    } else if (snapshot?.research_scope) {
      const plan = snapshot.research_scope.plan;
      setParams((p) => ({
        ...Object.fromEntries(
          [
            "initial_cash",
            "commission_rate",
            "minimum_commission",
            "slippage_bps",
            "max_participation",
            "corporate_action_policy",
          ].map((key) => [key, plan.account[key]]),
        ),
        start_date: plan.dates.evaluation_start,
        end_date: plan.dates.evaluation_end,
        decision_time: plan.signal_contract.decision_time,
      }));
    } else if (snapshot?.coverage)
      setParams((p) => {
        const { cash_payment_timing, ...rest } = p;
        return { ...rest, start_date: snapshot.coverage.start_date || "", end_date: snapshot.coverage.end_date || "" };
      });
  }, [snapshotId, strategyId]);
  const change = (key, value) => {
    setParams((p) => ({ ...p, [key]: value }));
    setRightsConfirmed(false);
  };
  return (
    <>
      <Heading
        eyebrow="BACKTEST CONFIGURATION"
        title="在同一套规则下检验策略。"
      >
        冻结输入后提交给独立 worker。执行是否成功，以任务与完整账本为准。
      </Heading>
      <div className="editor-layout">
        <Panel title="本次回测参数">
          {snapshot?.daily_research && <Help>日频研究：{snapshot.daily_research.plan.selection.current_label || `${snapshot.daily_research.plan.selection.security_ids.length}个历史证券身份`}，评价{snapshot.daily_research.plan.dates.evaluation_start}至{snapshot.daily_research.plan.dates.evaluation_end}。预热资料不计入账户收益。可修改受支持策略、资金和费用；每次运行独立记录实际参数，参数变化标为探索。股息税前，开盘代理成交。</Help>}
          {snapshot?.research_scope && (
            <p className="notice">
              冻结个案：{snapshot.research_scope.plan.selection.current_label}，
              评价 {snapshot.research_scope.plan.dates.evaluation_start} 至{" "}
              {snapshot.research_scope.plan.dates.evaluation_end}。
              预热资料不计入账户收益；仅允许本方案的固定策略与参数。此资料不代表全市场验收。
            </p>
          )}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (
                !snapshot?.daily_research && params.corporate_action_policy.rights_issue !== "block" &&
                !rightsConfirmed
              )
                return;
              enqueue("/backtests", {
                strategy_id: strategyId,
                snapshot_id: snapshotId,
                parameters: params,
              });
            }}
          >
            <div className="form-grid">
              <Field label="策略版本">
                <select
                  required
                  value={strategyId}
                  onChange={(e) => setStrategyId(e.target.value)}
                >
                  <option value="">选择策略版本</option>
                  {state.strategies.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name} · {short(s.id)}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="数据快照">
                <select
                  required
                  value={snapshotId}
                  onChange={(e) => setSnapshotId(e.target.value)}
                >
                  <option value="">选择数据快照</option>
                  {state.snapshots.map((s) => (
                    <option key={s.id} value={s.id}>
                      {evidenceLabels[s.evidence] || s.evidence} · {short(s.id)}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="开始日期">
                <input
                  required
                  type="date"
                  value={params.start_date}
                  onChange={(e) => change("start_date", e.target.value)}
                />
              </Field>
              <Field label="结束日期">
                <input
                  required
                  type="date"
                  min={params.start_date}
                  value={params.end_date}
                  onChange={(e) => change("end_date", e.target.value)}
                />
              </Field>
              {[
                ["initial_cash", "起始资金（元）", "1000000", "0.01"],
                ["commission_rate", "佣金比例", "0.0003", "0.00001"],
                ["minimum_commission", "最低佣金（元）", "5", "0.01"],
                ["slippage_bps", "单边滑点（基点）", "10", "1"],
                ["max_participation", "历史成交量参与上限", "0.01", "0.001"],
              ].map(([key, label, placeholder, step]) => (
                <Field
                  key={key}
                  label={label}
                  hint={
                    key === "max_participation"
                      ? "仅使用决策日及以前的成交量；0.01 表示 1%。"
                      : undefined
                  }
                >
                  <input
                    required
                    type="number"
                    min={key === "initial_cash" ? "0.01" : "0"}
                    max={
                      ["commission_rate", "max_participation"].includes(key)
                        ? "1"
                        : undefined
                    }
                    step={step}
                    value={params[key]}
                    onChange={(e) => change(key, e.target.value)}
                  />
                </Field>
              ))}
              <Field
                label="持有配股权益时如何处理"
                hint="只在账户实际享有配股权益时生效。主动放弃会失去这项权益；全额认购会扣减当时可用现金。"
              >
                <select
                  disabled={!!snapshot?.daily_research}
                  value={params.corporate_action_policy.rights_issue}
                  onChange={(event) =>
                    change("corporate_action_policy", {
                      rights_issue: event.target.value,
                    })
                  }
                >
                  <option value="block">先停止，等待确定（默认）</option>
                  <option value="decline">主动放弃这项配股权益</option>
                  <option value="subscribe_all_or_block">
                    全额认购，钱不够就停止
                  </option>
                </select>
              </Field>
              {snapshot?.daily_research && <Field label="派息现金何时可用于下单" hint="主方案为派息日收盘后到账；替代场景预先登记，两种都保留，不择优。">
                <select value={params.cash_payment_timing} onChange={(e) => change("cash_payment_timing", e.target.value)}>
                  <option value={closeCashTiming}>主方案：下一交易日起可买入</option>
                  <option value={openCashTiming}>时序情景：派息日开盘前可买入</option>
                </select>
              </Field>}
            </div>
            {!snapshot?.daily_research && <RightsIssueAcknowledgment
              choice={params.corporate_action_policy.rights_issue}
              checked={rightsConfirmed}
              onChange={setRightsConfirmed}
            />}
            <Help>
              资金、佣金和规模按本次表单保存；佣金与滑点属于研究假设。税费使用所选快照中的适用规则。
            </Help>
            {snapshot && (
              <div className="selected-data">
                <Badge evidence={snapshot.evidence} />
                <span>{coverageText(snapshot.coverage)}</span>
              </div>
            )}
            {snapshot && !snapshot.quality?.complete && (
              <Help danger>
                该快照存在关键缺口。后端将检查并阻断不满足条件的运行，不会静默删股或补零。
              </Help>
            )}
            <div className="form-footer">
              <Button
                kind="text"
                type="button"
                onClick={() => setPage("daily")}
              >
                查看任务队列
              </Button>
              <Button
                type="submit"
                icon="play"
                disabled={
                  busy ||
                  !strategyId ||
                  !snapshotId ||
                  (!snapshot?.daily_research && params.corporate_action_policy.rights_issue !== "block" &&
                    !rightsConfirmed)
                }
              >
                提交回测
              </Button>
            </div>
          </form>
        </Panel>
        <Panel title="执行合同" eyebrow="DAILY OPEN PROXY">
          <ol className="contract-list">
            <li>
              <b>T 日收盘</b>
              <p>冻结信号、目标股数、优先级与买入预算。</p>
            </li>
            <li>
              <b>T+1 开盘前</b>
              <p>处理已证实的权益、现金与可卖状态。</p>
            </li>
            <li>
              <b>T+1 开盘撮合</b>
              <p>以未复权开盘价代理；资金或预算不足时整单拒绝。</p>
            </li>
            <li>
              <b>保留全部结果</b>
              <p>包括成交、拒单、零交易、失败与不可计算原因。</p>
            </li>
          </ol>
          <div className="model-note">
            日线开盘代理模型
            <br />
            <span>不还原真实排队、冲击成本或日内止损。</span>
          </div>
        </Panel>
      </div>
    </>
  );
}
const metricDefinitions = [
  ["total_return", "累计收益", "pct"],
  ["annualized_return", "年化收益", "pct"],
  ["excess_return", "累计超额", "pct"],
  ["max_drawdown", "最大回撤", "pct"],
  ["drawdown_duration_days", "回撤持续天数"],
  ["volatility", "年化波动", "pct"],
  ["sharpe", "夏普比率"],
  ["win_rate", "闭合交易胜率", "pct"],
  ["profit_loss_ratio", "盈亏比"],
  ["turnover", "换手率", "pct"],
  ["average_exposure", "平均仓位", "pct"],
  ["total_cost", "总成本", "money"],
  ["rejection_ratio", "拒单比例", "pct"],
  ["closed_trade_count", "闭合交易数"],
];
function Results({
  state,
  busy,
  selectedRun,
  viewRun,
  enqueue,
  post,
  viewTask,
}) {
  const [tab, setTab] = useState("summary");
  const [group, setGroup] = useState("baseline");
  const [showHistory, setShowHistory] = useState(!selectedRun);
  const [downloadError, setDownloadError] = useState("");
  const report = resultPayload(selectedRun);
  const runKind = selectedRun?.run_kind || selectedRun?.kind;
  const replayOnly = runKind === "replay";
  const statisticalReport = report.statistics || report;
  const result = replayOnly ? report : report.runs?.[group] || report;
  const strategy = state.strategies.find(
    (s) => s.id === selectedRun?.strategy_id,
  );
  const snapshot = state.snapshots.find(
    (s) => s.id === selectedRun?.snapshot_id,
  );
  const metrics = result.metrics || {};
  const researchOnly = ["research", "rolling", "labels"].includes(runKind);
  const replayPassed = replayOnly && result.status === "completed" &&
    (!Object.hasOwn(selectedRun || {}, "status") || ["succeeded", "completed"].includes(selectedRun.status)) &&
    result.exact_match === true && result.difference_count === 0 &&
    result.frozen_local_inputs === true && result.source_identity_matches === true &&
    result.runtime_identity_matches === true && typeof result.expected_result_sha256 === "string" &&
    /^[a-f0-9]{64}$/.test(result.expected_result_sha256) &&
    result.expected_result_sha256 === result.actual_result_sha256;
  useEffect(() => {
    setTab(replayOnly ? "replay" : researchOnly ? "research" : "summary");
    setGroup("baseline");
    setShowHistory(!selectedRun);
  }, [selectedRun?.id, replayOnly, researchOnly]);
  return (
    <>
      <Heading
        eyebrow="RESULTS & ACCOUNTING"
        title="读结果，也读结果的边界。"
        action={
          selectedRun && (
            <div className="actions">
              <Button
                kind="secondary"
                onClick={() => setShowHistory((value) => !value)}
              >
                {showHistory ? "收起运行记录" : "切换运行记录"}
              </Button>
              {(selectedRun.run_kind || selectedRun.kind) === "backtest" && (
                <Button
                  kind="secondary"
                  icon="refresh"
                  disabled={busy}
                  onClick={() =>
                    enqueue(
                      `/runs/${encodeURIComponent(selectedRun.id)}/replay`,
                      {},
                    )
                  }
                >
                  按原输入复算核对
                </Button>
              )}
              <Button
                kind="secondary"
                icon="download"
                onClick={async () => {
                  setDownloadError("");
                  try { await downloadStoredRun(selectedRun.id); }
                  catch (error) { setDownloadError(error.message); }
                }}
              >
                导出完整记录
              </Button>
            </div>
          )
        }
      >
        净值、基准、成本、拒单与逐笔账本使用同一份冻结输入。
      </Heading>
      {downloadError && <Help danger>{downloadError}</Help>}
      {(!selectedRun || showHistory) && (
        <Panel title="运行记录">
          <Table
            rows={state.runs}
            empty="还没有运行。请先到回测配置提交任务；失败记录也会保留。"
            columns={[
              {
                key: "id",
                label: "运行编号",
                render: (v) => (
                  <button
                    className="table-link mono"
                    onClick={() => viewRun(v)}
                    disabled={busy}
                  >
                    {short(v)}
                  </button>
                ),
              },
              {
                key: "kind",
                label: "类型",
                render: (v, r) => kindLabel(r.run_kind || v),
              },
              {
                key: "strategy_id",
                label: "策略",
                render: (v, row) =>
                  ["labels", "rolling", "research"].includes(
                    row.run_kind || row.kind,
                  )
                    ? (row.run_kind || row.kind) === "labels"
                      ? "不适用 · 价格标签"
                      : "完整研究家族"
                    : state.strategies.find((s) => s.id === v)?.name ||
                      short(v),
              },
              {
                key: "status",
                label: "状态",
                render: (v) => <Badge status={v} />,
              },
              { key: "created_at", label: "创建时间", render: formatTime },
            ]}
          />
        </Panel>
      )}
      {selectedRun && (
        <>
          <div className="result-header">
            <div>
              <h2>{strategy?.name || "运行详情"}</h2>
              <span className="mono muted small">{selectedRun.id}</span>
            </div>
            <div className="actions">
              <Badge status={selectedRun.status || result.status} />
              {(result.detail_counts?.fills ??
                (Array.isArray(result.fills) ? result.fills.length : null)) ===
                0 &&
                isSuccessful(result.status) && (
                  <Badge status="zero_trades">零交易</Badge>
                )}
              <Badge evidence={result.evidence || snapshot?.evidence} />
            </div>
          </div>
          <div className="record-grid">
            <div>
              <small>
                <TermLabel>策略版本</TermLabel>
              </small>
              <b className="mono">
                {researchOnly
                  ? runKind === "labels"
                    ? "不适用 · 价格标签"
                    : "冻结家族比较"
                  : short(selectedRun.strategy_id || result.strategy_id)}
              </b>
            </div>
            <div>
              <small>
                <TermLabel>数据快照</TermLabel>
              </small>
              <b className="mono">
                {short(selectedRun.snapshot_id || result.snapshot_id)}
              </b>
            </div>
            <div>
              <small>
                <TermLabel>实际覆盖</TermLabel>
              </small>
              <b>
                {coverageText(
                  result.coverage ||
                    (result.anchor_start
                      ? {
                          start_date: result.anchor_start,
                          end_date: result.anchor_end,
                        }
                      : null) ||
                    (result.start_date ? result : null) ||
                    snapshot?.coverage,
                )}
              </b>
            </div>
            <div>
              <small>
                <TermLabel>执行模型</TermLabel>
              </small>
              <b>{replayOnly ? "冻结输入逐字段复算核对" : result.model || result.version || "未报告"}</b>
            </div>
          </div>
          {(result.evidence || snapshot?.evidence) === "synthetic" && (
            <Help>
              此结果来自合成示例，只证明流程与逻辑。收益、显著性和周期表现不能作为真实投资证据。
            </Help>
          )}
          {result.manifest?.research_scope && (
            <Help>
              本次仅研究{" "}
              {result.manifest.research_scope.plan.selection.current_label ||
                result.manifest.research_scope.plan.selection.security_ids.join(
                  "、",
                )}
              ， 评价区间{" "}
              {result.manifest.research_scope.plan.dates.evaluation_start} 至{" "}
              {result.manifest.research_scope.plan.dates.evaluation_end}。
              策略和账户参数已冻结。结果仅作此个案的描述，不代表统计显著性或全市场能力。
              {result.cash_reference && (
                <p>
                  零利息现金参照：初始资金 {result.cash_reference.initial_cash}{" "}
                  元，累计收益 0%；不发生交易。
                </p>
              )}
            </Help>
          )}
          {result.manifest?.daily_research && <Help>
            真实数据＋研究假设 · {result.manifest.research_classification?.classification === "baseline_parameters" ? "原登记参数运行" : "参数变更探索运行"}。
            {result.manifest.daily_research.plan.selection.current_label || `${result.manifest.daily_research.plan.selection.security_ids.length}个历史证券身份`}，实际评价{result.manifest.spec.start_date}至{result.manifest.spec.end_date}。历史原始版本未完全验证；次日开盘代理成交。
            {result.assumptions?.cash_payment_timing === closeCashTiming ? "派息日收盘后计入可用现金，次交易日起可买入。" : "此记录使用已登记的替代时序：派息日开盘前现金可用。"}
            金额为股息税前，结果只作描述，不输出显著性结论。
            <Detail title="实际参数变化、三层资格及研究假设" value={{ classification: result.manifest.research_classification, assumptions: result.manifest.daily_research, actual_spec: result.manifest.spec }} />
          </Help>}
          {runKind === "backtest" && result.evidence === "synthetic" && (
            <details className="details ai-explanation">
              <summary>DeepSeek 解释此合成结果（先预览，再手动发送）</summary>
              <AIWorkbench
                key={selectedRun.id}
                purpose="synthetic_explanation"
                state={state}
                busy={busy}
                post={post}
                viewTask={viewTask}
                runId={selectedRun.id}
                eligible={
                  result.evidence === "synthetic" && isSuccessful(result.status)
                }
              />
            </details>
          )}
          {result.warnings?.length > 0 && (
            <Help>
              {result.warnings.map((w, i) => (
                <p key={i}>{typeof w === "string" ? w : JSON.stringify(w)}</p>
              ))}
            </Help>
          )}
          {report.reason && (
            <Help danger>
              研究已阻断：{<IssueText value={report.reason} />}
              。此运行不提供显著性结论。
              {report.message && <p>{report.message}</p>}
            </Help>
          )}
          {result.error && (
            <Help danger>
              {typeof result.error === "string"
                ? result.error
                : result.error.message || JSON.stringify(result.error)}
            </Help>
          )}
          {report.runs && (
            <Panel
              title="宏观四组比较"
              aside={
                <span className="small muted">
                  实际覆盖周期 {report.observed_cycle_count ?? "未报告"} 个
                </span>
              }
            >
              <Help>
                周期数量不等于已证实相互独立。逐周期贡献属于账户盈亏分组，不是政策因果归因；累计收益差不是显著性检验。
              </Help>
              <Table
                rows={report.summary || []}
                columns={[
                  { key: "label", label: "组别" },
                  {
                    key: "metrics",
                    label: "累计收益",
                    render: (v) => formatValue(v?.total_return, "pct"),
                  },
                  {
                    key: "metrics",
                    label: "最大回撤",
                    render: (v) => formatValue(v?.max_drawdown, "pct"),
                  },
                  {
                    key: "metrics",
                    label: "成本",
                    render: (v) => formatValue(v?.total_cost, "money"),
                  },
                  { key: "fills", label: "成交次数" },
                  {
                    key: "incremental_total_return",
                    label: "相对基础收益差",
                    render: (v) => formatValue(v, "pct"),
                  },
                ]}
              />
              <Field label="查看对应组的完整净值与账本">
                <select
                  value={group}
                  onChange={(e) => setGroup(e.target.value)}
                >
                  {[
                    ["baseline", "基础策略"],
                    ["factor_switch", "仅切换因子"],
                    ["exposure_only", "仅调整仓位"],
                    ["both", "两者同时"],
                  ].map(([key, label]) => (
                    <option key={key} value={key}>
                      {label}
                    </option>
                  ))}
                </select>
              </Field>
              <Detail
                title="逐周期账户贡献"
                value={report.cycle_contributions}
              />
            </Panel>
          )}
          {Array.isArray(statisticalReport.candidates) && (
            <Panel
              title="候选相对基线的正式检验"
              aside={
                <span className="small muted">
                  共同日期 {statisticalReport.observations ?? "未报告"} · 家族{" "}
                  {statisticalReport.family_size ?? "未报告"}
                </span>
              }
            >
              <Help>
                已确认时间序列假设不代表假设必然成立。此 p
                值只检验税费后日账户收益均值差；完整家族一次 Holm 校正。
              </Help>
              <Table
                rows={statisticalReport.candidates}
                columns={[
                  {
                    key: "candidate",
                    label: "候选",
                    render: (v) => <span className="mono">{short(v)}</span>,
                  },
                  {
                    key: "mean_increment",
                    label: "日均增量",
                    render: (v) => formatValue(v, "pct"),
                  },
                  { key: "raw_p", label: "单侧 p 值", render: formatValue },
                  {
                    key: "holm_p",
                    label: "Holm 校正 p 值",
                    render: formatValue,
                  },
                  {
                    key: "reject_null",
                    label: "主检验",
                    render: (v) =>
                      v === true ? "拒绝零假设" : "不足以拒绝零假设",
                  },
                ]}
              />
              <Detail
                title="10 / 40 日块长敏感性与完整协议"
                value={{
                  protocol: statisticalReport.protocol,
                  candidates: statisticalReport.candidates,
                }}
              />
            </Panel>
          )}
          {runKind === "rolling" && (
            <RollingReport key={selectedRun.id} report={report} />
          )}
          {runKind === "labels" && (
            <Panel
              title="价格标签分类与逐行结果"
              aside={
                <span className="small muted">
                  实际行数 {report.rows_count ?? "未报告"}
                </span>
              }
            >
              <Help>
                这是未复权价格标签，不含税费，也不是卖出规则或可执行账户收益。标签到期日在可见截止日之后时，保持“尚未成熟”，不会填零。
              </Help>
              <Table
                rows={report.summary || []}
                columns={[
                  { key: "horizon", label: "期限（交易日）" },
                  { key: "valid", label: "有效" },
                  { key: "invalid", label: "无效" },
                  { key: "immature", label: "尚未成熟" },
                ]}
              />
              <PagedDetailTable
                result={report}
                table="labels"
                empty="此结果没有逐行标签，请查看完整规格或任务失败原因。"
                columns={[
                  { key: "security_id", label: "稳定证券身份" },
                  { key: "anchor_date", label: "观察日" },
                  { key: "horizon", label: "期限" },
                  { key: "entry_date", label: "开始日期" },
                  { key: "label_end_date", label: "到期日期" },
                  {
                    key: "return",
                    label: "价格收益",
                    render: (value) => formatValue(value, "pct"),
                  },
                  {
                    key: "status",
                    label: "状态",
                    render: (value) => <Badge status={value} />,
                  },
                  {
                    key: "reason",
                    label: "无效或未成熟原因",
                    render: (value) =>
                      value ? <IssueText value={value} /> : "—",
                  },
                ]}
              />
            </Panel>
          )}
          <div className="tabs" role="tablist" aria-label="结果类别">
            {(replayOnly
              ? [["replay", "复算核对"], ["manifest", "完整规格"]]
              : researchOnly
              ? [
                  ["research", "检验规格与敏感性"],
                  ["manifest", "完整规格"],
                ]
              : [
                  ["summary", "绩效总览"],
                  ["periods", "分时期比较"],
                  ["orders", "订单与拒单"],
                  ["fills", "成交记录"],
                  ["ledger", "账户账本"],
                  ["research", "研究与敏感性"],
                  ["manifest", "完整规格"],
                ]
            ).map(([id, label]) => (
              <button
                role="tab"
                aria-selected={tab === id}
                className={tab === id ? "selected" : ""}
                key={id}
                onClick={() => setTab(id)}
              >
                {label}
              </button>
            ))}
          </div>
          {tab === "replay" && replayOnly && (
            <Panel title={replayPassed ? "复算核对通过" : "复算尚未通过"}>
              <Help danger={!replayPassed}>
                {replayPassed ? "使用本地冻结输入重新计算，结果逐字段完全一致。" :
                  result.message || (typeof result.error === "string" ? result.error : result.error?.message) ||
                  "尚无完整的一致性结论，请查看任务状态与完整规格。"}
                <p>差异数量：{Number.isInteger(result.difference_count) ? result.difference_count : "未完成核对"}。</p>
                <p>这份记录保存复算核对结论；净值、订单与逐日账本保存在原回测中。</p>
              </Help>
              {selectedRun.original_run_id && <Button
                kind="secondary" disabled={busy}
                onClick={() => viewRun(selectedRun.original_run_id)}
              >打开原回测结果与账本</Button>}
              <Detail title="核对依据与差异位置" value={result} />
            </Panel>
          )}
          {tab === "summary" && !researchOnly && !replayOnly && (
            <>
              <div className="metrics-grid result-metrics">
                {metricDefinitions.map(([key, label, format]) => (
                  <Metric
                    key={key}
                    label={label}
                    value={formatValue(metrics[key], format)}
                    sub={
                      typeof metrics[key] === "object"
                        ? metrics[key]?.reason
                        : metrics.unavailable?.[key]
                    }
                  />
                ))}
              </div>
              <Panel
                title="策略与基准净值"
                aside={
                  <span className="small muted">
                    主超额：策略净值 ÷ 基准净值 − 1
                  </span>
                }
              >
                <Curve run={result} />
              </Panel>
              <Help>
                日线开盘代理模型 · 已扣交易税费与滑点，股息税前。年化按 252
                个交易日，夏普默认无风险利率为
                0。缺少基准时不替换基准；零交易、零波动或样本不足的指标显示不可计算。
              </Help>
            </>
          )}
          {tab === "periods" && (
            <Panel title="分时期表现">
              <Help>
                连续账户分段与各区间重新初始化是不同的实验；只展示后端实际提供的结果，不由网页替代计算。
              </Help>
              <h3>连续账户分段</h3>
              <PeriodTable
                rows={
                  Array.isArray(result.periods)
                    ? result.periods
                    : result.periods?.continuous
                }
              />
              <h3 className="section-label">各区间独立初始化</h3>
              <PeriodTable
                rows={result.periods?.independent || result.independent_periods}
              />
              {result.annual_performance && <><h3 className="section-label">同一连续账户的逐年表现</h3><Help>年度首日纳入涨跌。基准为价格指数，按上一交易日收盘起算，不含股息；账户跨年保留现金、持仓和应收权益。</Help><DynamicTable rows={result.annual_performance.map((row) => ({ year: row.year, start_date: row.start_date, end_date: row.end_date, initial_equity: row.initial_equity, benchmark_base_date: row.benchmark_base_date, benchmark_return: row.benchmark_return, ...row.metrics }))} /></>}
            </Panel>
          )}
          {tab === "orders" && (
            <Panel title="全部订单与拒单原因">
              <PagedDetailTable
                result={result}
                table="orders"
                empty="本次运行没有订单记录；这不等于盈利，也不等于失败。"
              />
            </Panel>
          )}
          {tab === "fills" && (
            <Panel title="成交记录">
              <PagedDetailTable
                result={result}
                table="fills"
                empty="本次运行没有成交。请结合订单拒绝原因和信号记录判断。"
              />
            </Panel>
          )}
          {tab === "ledger" && (
            <Panel title="账户账本">
              <PagedDetailTable
                result={result}
                table="ledger"
                empty="本次运行尚无可用账本。失败或被阻断的运行不能据此得出账户结论。"
              />
            </Panel>
          )}
          {tab === "research" && (
            <Panel title="研究结果与敏感性">
              {result.derived_scenarios && <><Help>每个分段独立开户和滑点场景分别保留参数、结果与完整账本。通过明细表中的场景编号对应，不能将重新开户的结果拼成连续收益。</Help><DynamicTable rows={result.derived_scenarios.map(({ scenario_id, kind, start_date, end_date, metrics, detail_counts }) => ({ scenario_id, kind, start_date, end_date, ...metrics, detail_counts }))} /></>}
              <Detail
                title="完整研究与敏感性记录"
                value={report.research || result.sensitivity || report}
              />
            </Panel>
          )}
          {tab === "manifest" && (
            <Panel title="可复现完整记录">
              <JSONText value={selectedRun} fieldContext="run" />
              <DetailBrowser
                key={`${selectedRun.id}:${group}`}
                result={result}
              />
            </Panel>
          )}
        </>
      )}
    </>
  );
}
function PeriodTable({ rows }) {
  return (
    <Table
      rows={rows || []}
      empty="本次运行未提供此类分段结果。"
      columns={[
        { key: "label", label: "时期" },
        { key: "start_date", label: "开始" },
        { key: "end_date", label: "结束" },
        {
          key: "metrics",
          label: "累计收益",
          render: (v) => formatValue(v?.total_return, "pct"),
        },
        {
          key: "metrics",
          label: "最大回撤",
          render: (v) => formatValue(v?.max_drawdown, "pct"),
        },
        {
          key: "metrics",
          label: "夏普",
          render: (v) => formatValue(v?.sharpe),
        },
        {
          key: "metrics",
          label: "超额收益",
          render: (v) => formatValue(v?.excess_return, "pct"),
        },
      ]}
    />
  );
}
function AdoptionCriteriaFields({ value = {}, onChange, disabled = false }) {
  const change = (key, next) => {
    const updated = { ...value };
    if (next === "") delete updated[key];
    else updated[key] = next;
    onChange(updated);
  };
  return (
    <div className="form-grid">
      <Field
        label="采用最低累计收益"
        hint="可留空；0 表示至少不亏，0.10 表示至少 10%。"
      >
        <input
          inputMode="decimal"
          disabled={disabled}
          value={value.min_total_return ?? ""}
          onChange={(e) => change("min_total_return", e.target.value)}
        />
      </Field>
      <Field
        label="采用最低收益增量"
        hint="相对基线的累计收益差；0.01 表示至少高 1 个百分点，可留空。"
      >
        <input
          inputMode="decimal"
          disabled={disabled}
          value={value.min_incremental_total_return ?? ""}
          onChange={(e) =>
            change("min_incremental_total_return", e.target.value)
          }
        />
      </Field>
      <Field
        label="采用最大回撤上限"
        hint="可留空；填写 0 至 1，0.20 表示最大回撤不超过 20%。"
      >
        <input
          inputMode="decimal"
          disabled={disabled}
          value={value.max_drawdown_lte ?? ""}
          onChange={(e) => change("max_drawdown_lte", e.target.value)}
        />
      </Field>
    </div>
  );
}

function CriteriaChecks({ rows = [] }) {
  return (
    <Table
      rows={rows}
      empty="没有已完成的逐项门槛判断。"
      columns={[
        { key: "criterion", label: "门槛项目", render: criterionLabel },
        { key: "operator", label: "比较关系" },
        {
          key: "threshold",
          label: "登记门槛",
          render: (v, row) => objectiveValue(v, row.metric),
        },
        {
          key: "actual",
          label: "实际指标",
          render: (v, row) => objectiveValue(v, row.metric),
        },
        {
          key: "passed",
          label: "逐项判断",
          render: (v) =>
            v === true ? "达到" : v === false ? "未达到" : "尚不能判断",
        },
      ]}
    />
  );
}

function AdoptionAssessment({ assessment }) {
  return (
    <div className="adoption-assessment">
      <h3>
        <TermLabel termId="adoption_criteria">
          {adoptionLabel(assessment)}
        </TermLabel>
      </h3>
      <p className="small muted">
        {assessment?.message ||
          "未登记或旧记录未保存采用门槛，不能据此声称通过。"}
      </p>
      {assessment?.checks?.length > 0 && (
        <CriteriaChecks rows={assessment.checks} />
      )}
      <p className="small muted">
        数值门槛不等于统计显著性，也不自动采用策略。人工采用会保留原判断。
      </p>
    </div>
  );
}

function RollingPolicyFields({ protocol, onChange, disabled }) {
  let parsed;
  try {
    parsed = parseObject(protocol, "滚动研究协议");
  } catch {
    return <Help danger>请先修正下方协议 JSON，再编辑目标与门槛。</Help>;
  }
  const update = (section, key, value) =>
    onChange(patchResearchProtocol(protocol, section, key, value));
  return (
    <>
      <Field
        label="调参主目标"
        hint="累计收益与夏普越高越好，最大回撤越低越好；精确同分按原网格顺序。"
      >
        <select
          disabled={disabled}
          value={parsed.selection?.metric || ""}
          onChange={(e) => update("selection", "metric", e.target.value)}
        >
          <option value="" disabled>
            请在协议中登记目标
          </option>
          {Object.entries(researchObjectives).map(([key, item]) => (
            <option key={key} value={key}>
              {objectiveLabel(key, item.direction)}
            </option>
          ))}
        </select>
      </Field>
      <Field
        label="调参最大回撤上限"
        hint="可留空；0.20 表示不超过 20%。只在合格变体中选参；某候选没有合格变体时停止完整家族，不删除候选。"
      >
        <input
          inputMode="decimal"
          disabled={disabled}
          value={parsed.risk_constraints?.max_drawdown_lte ?? ""}
          onChange={(e) =>
            update("risk_constraints", "max_drawdown_lte", e.target.value)
          }
        />
      </Field>
      <h3>
        <TermLabel termId="adoption_criteria">预登记采用门槛</TermLabel>
      </h3>
      <p className="small muted">
        以下门槛在连续资金账户完成后评价，全部留空表示未登记。它们不反向筛选测试候选，也不改变
        p 值含义。
      </p>
      <AdoptionCriteriaFields
        value={parsed.adoption_criteria || {}}
        disabled={disabled}
        onChange={(value) =>
          onChange(
            JSON.stringify({ ...parsed, adoption_criteria: value }, null, 2),
          )
        }
      />
    </>
  );
}

function RollingReport({ report }) {
  const [attemptIndex, setAttemptIndex] = useState("");
  const [accountTab, setAccountTab] = useState("equity");
  const attempts = report.attempts || [];
  const selected = attempts.find(
    (item) => String(item.attempt_index) === attemptIndex,
  );
  const account =
    selected?.result?.kind === "factor_fit" ? null : selected?.result;
  const fits = (report.folds || []).flatMap((fold) =>
    (fold.training?.fits || []).map((fit) => ({
      ...fit,
      test_year: fold.test_year,
    })),
  );
  const range = (days) =>
    days?.length ? `${days[0]} — ${days[days.length - 1]}` : "未报告";
  const scores = (report.folds || []).flatMap((fold) =>
    Object.entries(fold.selection || {}).flatMap(([candidate, selection]) =>
      (selection.scores || []).map((score) => ({
        ...score,
        test_year: fold.test_year,
        candidate,
        metric:
          score.metric ||
          selection.objective?.metric ||
          report.protocol?.selection?.metric,
        direction:
          score.direction ||
          selection.objective?.direction ||
          report.protocol?.selection?.direction,
        selected: selection.selected_variant_id === score.variant_id,
        frozen: selection.frozen_before_test,
      })),
    ),
  );
  return (
    <>
      <Panel title="预登记采用门槛判断">
        <Help>
          滚动研究按连续资金账户评价采用门槛；下方正式 p
          值仍来自年度独立账户的日收益均值差。达到门槛不表示已获得显著性或真实市场证据。
        </Help>
        {report.adoption_assessment?.candidates?.length ? (
          report.adoption_assessment.candidates.map((item) => (
            <div key={item.candidate_id}>
              <h3>{item.candidate_id}</h3>
              <AdoptionAssessment assessment={item} />
            </div>
          ))
        ) : (
          <AdoptionAssessment
            assessment={
              Object.keys(report.protocol?.adoption_criteria || {}).length
                ? {
                    status: "blocked",
                    message:
                      "已登记采用门槛，但本次没有形成完整判断；不能声称通过。",
                  }
                : null
            }
          />
        )}
        <Detail
          title="采用门槛与完整判断记录"
          value={
            report.adoption_assessment || {
              criteria: report.protocol?.adoption_criteria || {},
              status: "not_reported",
            }
          }
        />
      </Panel>
      {report.continuous_accounts && (
        <Panel title="跨年连续资金账户">
          <Help>
            {report.continuous_accounts.definition}{" "}
            这组账户只在起点初始化资金，持仓和现金延续到下一年，模型按已冻结日程切换。下方正式统计仍使用年度独立测试序列，不能把两组数字混用。
          </Help>
          <Badge status={report.continuous_accounts.status} />
          <Table
            rows={report.continuous_accounts.summary || []}
            columns={[
              { key: "id", label: "基线或候选" },
              {
                key: "metrics",
                label: "累计收益",
                render: (value) => formatValue(value?.total_return, "pct"),
              },
              {
                key: "metrics",
                label: "最大回撤",
                render: (value) => formatValue(value?.max_drawdown, "pct"),
              },
              {
                key: "metrics",
                label: "成本",
                render: (value) => formatValue(value?.total_cost, "money"),
              },
              { key: "observations", label: "共同日期数" },
              {
                key: "id",
                label: "账户结果",
                render: (value) => (
                  <button
                    className="table-link"
                    onClick={() => {
                      setAttemptIndex(
                        String(report.continuous_accounts.runs[value]),
                      );
                      setAccountTab("equity");
                    }}
                  >
                    在下方查看此连续账户
                  </button>
                ),
              },
            ]}
          />
          <Detail
            title="冻结模型日程与跨年账户说明"
            value={report.continuous_accounts}
          />
        </Panel>
      )}
      {report.descriptive && (
        <Panel title="相关性、目标重合与加入或移除因子">
          <Help>
            以下是描述性比较，不提供额外 p
            值。收益与回撤由各年度独立账户日收益形成描述性复利指数，不能当作连续可交易资金曲线；成本为年度账户费用与滑点的人民币合计。
          </Help>
          <h3>同一组外层日期的结果摘要</h3>
          <Table
            rows={report.descriptive.series_summary || []}
            columns={[
              { key: "id", label: "基线或候选" },
              { key: "observations", label: "共同日期数" },
              { key: "annual_accounts", label: "独立年度账户数" },
              {
                key: "total_return",
                label: "年度重置描述性收益",
                render: (value) => formatValue(value, "pct"),
              },
              {
                key: "max_drawdown",
                label: "描述性指数最大回撤",
                render: (value) => formatValue(value, "pct"),
              },
              {
                key: "total_cost",
                label: "年度成本合计",
                render: (value) => formatValue(value, "money"),
              },
            ]}
          />
          <h3 className="section-label">收益相关与目标意向重合</h3>
          <p className="small muted">
            相关性比较完整共同日期的账户收益，不是因子原值。重合度比较每日正权重目标证券：未更新时延续上一明确目标，每年清空；它不等于实际持仓或成交重合。
          </p>
          <Table
            rows={report.descriptive.pairwise_comparisons || []}
            columns={[
              { key: "left", label: "版本 A" },
              { key: "right", label: "版本 B" },
              {
                key: "return_pearson_correlation",
                label: "日收益相关系数",
                render: (value, row) =>
                  value === null ? (
                    <IssueText value={row.correlation_unavailable_reason} />
                  ) : (
                    formatValue(value)
                  ),
              },
              {
                key: "signal_overlap",
                label: "目标意向重合度",
                render: (value) =>
                  value?.jaccard === null ? (
                    <IssueText value={value.unavailable_reason} />
                  ) : (
                    formatValue(value?.jaccard, "pct")
                  ),
              },
              {
                key: "signal_overlap",
                label: "共同目标 / 全部目标",
                render: (value) =>
                  `${value?.intersection_count ?? "未报告"} / ${value?.union_count ?? "未报告"}`,
              },
            ]}
          />
          <h3 className="section-label">
            <TermLabel termId="factor_correlation">
              同日同证券的因子值相关性
            </TermLabel>
          </h3>
          <p className="small muted">
            只比较测试期同一天、同一证券的共同有效因子值，使用该折冻结的预处理。每个证券日权重相同；它不等于账户收益相关性，也不提供显著性结论。
          </p>
          <Table
            rows={report.descriptive.factor_correlations?.pairs || []}
            empty="本次没有可成对比较的通用因子值。"
            columns={[
              { key: "left", label: "因子 A" },
              { key: "right", label: "因子 B" },
              {
                key: "pearson",
                label: "因子值相关系数",
                render: (value, row) =>
                  value == null
                    ? row.unavailable_reason || "不可计算"
                    : formatValue(value),
              },
              { key: "observations", label: "共同有效证券日数" },
              { key: "excluded_not_jointly_valid", label: "排除的证券日数" },
            ]}
          />
          <Detail
            title="每折因子定义与冻结模型"
            value={
              report.descriptive.factor_correlations?.definitions_by_fold || []
            }
          />
          <h3 className="section-label">加入或移除单因子的变化</h3>
          <p className="small muted">
            差值均为加入后的终点减去起点；移除时方向相反。正回撤差代表回撤变大，正成本差代表成本增加。只有预登记且通过单一变化检查的关系才会出现在这里。
          </p>
          <Table
            rows={report.descriptive.ablation_comparisons || []}
            empty="本协议没有登记可比较的加入或移除关系；不能事后补成消融结论。"
            columns={[
              { key: "from_candidate", label: "加入前" },
              { key: "to_candidate", label: "加入后" },
              { key: "added_factor", label: "加入的因子" },
              {
                key: "total_return_difference",
                label: "描述性收益差",
                render: (value) => formatValue(value, "pct"),
              },
              {
                key: "max_drawdown_difference",
                label: "回撤差（正值更大）",
                render: (value) => formatValue(value, "pct"),
              },
              {
                key: "total_cost_difference",
                label: "成本差",
                render: (value) => formatValue(value, "money"),
              },
            ]}
          />
        </Panel>
      )}
      <Panel title="滚动执行与外层结果">
        <Help>
          正式统计使用各测试年从相同现金独立起算的日收益，其拼接没有模拟跨年转换成本。若本次另有连续资金账户，会在上方单列并保留实际账本。即使流程完成，统计检验仍可能因假设未确认、退化或样本不足而阻断。
        </Help>
        <div className="record-grid">
          <div>
            <small>
              <TermLabel>已形成外层折数</TermLabel>
            </small>
            <b>{report.folds?.length ?? 0}</b>
          </div>
          <div>
            <small>
              <TermLabel>主账户已完成 / 计划</TermLabel>
            </small>
            <b>
              {report.budget?.completed_primary_runs ?? "未报告"} /{" "}
              {report.budget?.planned_primary_runs ?? "未报告"}
            </b>
          </div>
          <div>
            <small>
              <TermLabel>含敏感性与期间账户</TermLabel>
            </small>
            <b>
              {report.budget?.completed_account_runs ?? "未报告"} /{" "}
              {report.budget?.planned_account_runs ?? "未报告"}
            </b>
          </div>
          <div>
            <small>
              <TermLabel>正式统计状态</TermLabel>
            </small>
            <b>
              {report.significance_available
                ? "已形成检验结果"
                : "未形成显著性结论"}
            </b>
          </div>
        </div>
        {report.statistics?.reason && (
          <Help danger>
            统计已阻断：{<IssueText value={report.statistics.reason} />}
          </Help>
        )}
        <Table
          rows={report.folds || []}
          columns={[
            { key: "test_year", label: "测试年" },
            {
              key: "account_dates",
              label: "三年历史",
              render: (value) => range(value?.train),
            },
            {
              key: "account_dates",
              label: "调参账户日期",
              render: (value) => range(value?.tune),
            },
            {
              key: "account_dates",
              label: "外层账户日期",
              render: (value) => range(value?.test),
            },
            {
              key: "training",
              label: "训练处理",
              render: (value) =>
                value?.fit_performed === true
                  ? `已拟合并冻结 ${value.fits?.length ?? 0} 份参数`
                  : value?.fit_performed === false
                    ? "只核验与预热 · 未拟合"
                    : "请核对完整记录",
            },
          ]}
        />
        <Table
          rows={fits}
          empty="本次没有实际拟合产物；固定规则不能称为模型训练成功。"
          columns={[
            { key: "test_year", label: "测试年" },
            { key: "candidate_id", label: "候选" },
            {
              key: "variant_id",
              label: "参数变体",
              render: (value) => value || "固定基线",
            },
            { key: "model_sha256", label: "训练模型指纹", render: short },
            {
              key: "training_input_sha256",
              label: "训练输入指纹",
              render: short,
            },
          ]}
        />
        <Detail title="逐折标签隔离、成熟性与选择记录" value={report.folds} />
      </Panel>
      <Panel title="调参年全部参数试验">
        <Help>
          先按已登记风险门槛检查资格，再按主目标及正确方向选择。未达标、不可计算和未选变体均保留；不能用外层测试结果倒改选参。
        </Help>
        <Table
          rows={scores}
          empty="尚未完成可供选参的账户。"
          columns={[
            { key: "test_year", label: "对应测试年" },
            { key: "candidate", label: "候选" },
            { key: "variant_id", label: "参数变体" },
            {
              key: "metric",
              label: "调参主目标",
              render: (value, row) => objectiveLabel(value, row.direction),
            },
            {
              key: "objective_value",
              label: "主目标数值",
              render: (value, row) => objectiveValue(value, row.metric),
            },
            {
              key: "eligible",
              label: "调参资格",
              render: (value, row) =>
                value === false
                  ? "未达到风险门槛"
                  : value === true
                    ? row.risk_checks?.length
                      ? "达到风险门槛"
                      : "可参与选参（未登记风险门槛）"
                    : "旧记录未报告或尚不能判断",
            },
            {
              key: "total_return",
              label: "调参年税费后累计收益",
              render: (value) => formatValue(value, "pct"),
            },
            {
              key: "selected",
              label: "选择结果",
              render: (value) =>
                value ? "已选，随后进入外层测试" : "保留未选结果",
            },
            {
              key: "frozen",
              label: "选择时点",
              render: (value) =>
                value === true ? "测试账户运行前冻结" : "未核验",
            },
          ]}
        />
        {scores.some((row) => row.risk_checks?.length) && (
          <details>
            <summary>逐变体风险门槛实值</summary>
            {scores
              .filter((row) => row.risk_checks?.length)
              .map((row) => (
                <div
                  key={`${row.test_year}-${row.candidate}-${row.variant_id}`}
                >
                  <h3>
                    {row.test_year} · {row.candidate} · {row.variant_id}
                  </h3>
                  <CriteriaChecks rows={row.risk_checks} />
                </div>
              ))}
          </details>
        )}
      </Panel>
      <Panel
        title="逐次账户尝试与账本"
        aside={account && <Badge evidence={account.evidence} />}
      >
        <Field label="查看滚动研究中的独立账户">
          <select
            value={attemptIndex}
            onChange={(event) => {
              setAttemptIndex(event.target.value);
              setAccountTab("equity");
            }}
          >
            <option value="">选择实际执行的账户</option>
            {attempts.map((item) => (
              <option
                key={item.attempt_index}
                value={String(item.attempt_index)}
              >
                {item.phase === "continuous_test"
                  ? "跨年连续"
                  : `${item.test_year} 年折`}{" "}
                ·{" "}
                {item.phase === "continuous_test"
                  ? "连续测试"
                  : item.phase === "train"
                    ? "训练拟合"
                    : item.phase === "tune"
                      ? "调参"
                      : "外层测试"}{" "}
                · {item.candidate_id} · {rollingVariantLabel(item)} ·{" "}
                {statusLabels[item.status] || item.status}
              </option>
            ))}
          </select>
        </Field>
        {selected?.reason && (
          <Help danger>{<IssueText value={selected.reason} />}</Help>
        )}
        {selected?.result?.kind === "factor_fit" && (
          <>
            <Help>
              这是训练阶段冻结的因子参数。金额、成交和账户收益请查看对应的调参或测试账户。
            </Help>
            <Detail title="冻结训练产物与原始参数" value={selected.result} />
          </>
        )}
        {account && (
          <>
            <div className="record-grid">
              <div>
                <small>
                  <TermLabel>账户实际日期</TermLabel>
                </small>
                <b>
                  {selected.start_date} — {selected.end_date}
                </b>
              </div>
              <div>
                <small>
                  <TermLabel>累计收益</TermLabel>
                </small>
                <b>{formatValue(account.metrics?.total_return, "pct")}</b>
              </div>
              <div>
                <small>
                  <TermLabel>最大回撤</TermLabel>
                </small>
                <b>{formatValue(account.metrics?.max_drawdown, "pct")}</b>
              </div>
              <div>
                <small>
                  <TermLabel>账本核验</TermLabel>
                </small>
                <b>
                  {account.accounting_validated === true ? "已闭合" : "未通过"}
                </b>
              </div>
            </div>
            <div className="tabs" role="tablist" aria-label="独立账户内容">
              {[
                [
                  "equity",
                  selected.phase === "continuous_test"
                    ? "连续净值"
                    : "当年净值",
                ],
                ["orders", "订单与拒单"],
                ["fills", "成交"],
                ["ledger", "账本"],
              ].map(([id, label]) => (
                <button
                  key={id}
                  role="tab"
                  aria-selected={accountTab === id}
                  className={accountTab === id ? "selected" : ""}
                  onClick={() => setAccountTab(id)}
                >
                  {label}
                </button>
              ))}
            </div>
            {accountTab === "equity" ? (
              <Curve run={account} />
            ) : (
              <PagedDetailTable result={account} table={accountTab} />
            )}
            <Detail title="此独立账户完整结果" value={account} />
            <DetailBrowser key={attemptIndex} result={account} />
          </>
        )}
      </Panel>
    </>
  );
}
function Research(props) {
  const [mode, setMode] = useState("rolling");
  return (
    <>
      <div className="tabs" role="tablist" aria-label="研究方式">
        {[
          ["rolling", "滚动训练与外层测试"],
          ["accounts", "已有账户比较"],
        ].map(([id, label]) => (
          <button
            key={id}
            role="tab"
            aria-selected={mode === id}
            className={mode === id ? "selected" : ""}
            onClick={() => setMode(id)}
          >
            {label}
          </button>
        ))}
      </div>
      {mode === "rolling" ? (
        <RollingResearch {...props} />
      ) : (
        <AccountResearch {...props} />
      )}
    </>
  );
}
const rollingTemplate = {
  family_id: "fixed-rule-demo-review-required",
  baseline: {
    id: "hold",
    strategy: {
      kind: "buy_hold",
      price_basis: "raw",
      weights: { DEMO_SH: "0.3", DEMO_SZ: "0.3", DEMO_BJ: "0.3" },
    },
  },
  candidates: [
    {
      id: "moving-average",
      strategy: {
        kind: "moving_average",
        lookback: 20,
        price_basis: "raw",
        weights: { DEMO_SH: "0.3", DEMO_SZ: "0.3", DEMO_BJ: "0.3" },
      },
      parameter_grid: { lookback: [5, 20] },
    },
  ],
  execution: {
    initial_cash: "1000000",
    commission_rate: "0.0003",
    minimum_commission: "5",
    slippage_bps: "10",
    max_participation: "0.01",
    corporate_action_policy: { rights_issue: "block" },
  },
  training_mode: "fixed_no_fit",
  selection: {
    metric: "total_return",
    direction: "maximize",
    tie_break: "grid_order",
  },
  risk_constraints: {},
  adoption_criteria: {},
  label_horizons: [1, 3, 5, 7, 10],
  budget: {
    max_candidates: 10,
    max_parameter_variants: 30,
    max_account_runs: 200,
  },
  statistics: {
    alpha: 0.05,
    bootstrap_samples: 9999,
    block_length: 20,
    sensitivity_blocks: [10, 40],
    seed: 20261004,
    min_observations: 252,
  },
};
const genericFactorsTemplate = [
  {
    id: "momentum",
    kind: "momentum",
    lookback: 20,
    op: ">",
    threshold: { train_quantile: "0.5" },
    preprocessing: { missing: "invalid", standardize: "train_zscore" },
  },
  {
    id: "volume",
    kind: "volume_ratio",
    lookback: 5,
    op: ">",
    threshold: "1",
    preprocessing: { missing: "invalid", standardize: "none" },
  },
];
function RollingResearch({ state, busy, enqueue, viewRun, post }) {
  const [snapshotId, setSnapshotId] = useState(state.snapshots[0]?.id || "");
  const [protocol, setProtocol] = useState(
    JSON.stringify(rollingTemplate, null, 2),
  );
  const [confirmed, setConfirmed] = useState(false);
  const [rightsConfirmed, setRightsConfirmed] = useState(false);
  const rightsChoice = rightsChoiceFromJson(protocol, "execution");
  useEffect(() => setRightsConfirmed(false), [protocol, snapshotId]);
  const [localError, setLocalError] = useState("");
  const [factorWindows, setFactorWindows] = useState("5, 20");
  const [factorMode, setFactorMode] = useState("moving_average");
  const [factorSpecs, setFactorSpecs] = useState(
    JSON.stringify(genericFactorsTemplate, null, 2),
  );
  const snapshot = state.snapshots.find((item) => item.id === snapshotId);
  const generateFamily = async () => {
    setLocalError("");
    try {
      const parsed = parseObject(protocol, "滚动研究协议");
      const windows = factorWindows
        .split(/[\s,，]+/)
        .filter(Boolean)
        .map(Number);
      if (
        factorMode === "moving_average" &&
        (!windows.length ||
          windows.length > 7 ||
          windows.some(
            (value) => !Number.isInteger(value) || value < 2 || value > 252,
          ) ||
          new Set(windows).size !== windows.length)
      )
        throw new Error(
          "请填写 1 至 7 个不重复的均线窗口，每个为 2 至 252 的整数。",
        );
      const factors =
        factorMode === "moving_average"
          ? windows.map((value) => ({
              id: `ma${value}`,
              kind: "moving_average",
              lookback: value,
            }))
          : JSON.parse(factorSpecs);
      if (!Array.isArray(factors) || !factors.length || factors.length > 7)
        throw new Error(
          "通用因子候选必须是含 1 至 7 项的 JSON 数组。每项须写明定义、比较条件和需要的训练处理。",
        );
      const family = await post(
        "/factor-families",
        {
          family_id: parsed.family_id,
          weights: parsed.baseline?.strategy?.weights,
          priority: parsed.baseline?.strategy?.priority || [],
          factors,
          max_depth: 2,
        },
        "完整因子家族已保存并载入待运行协议；尚未提交滚动研究。",
      );
      if (family) {
        setProtocol(
          JSON.stringify(
            {
              ...parsed,
              family_id: family.family_id,
              baseline: family.baseline,
              candidates: family.candidates,
              ablation_edges: family.ablation_edges,
              training_mode: family.training_mode || "fixed_no_fit",
            },
            null,
            2,
          ),
        );
        setConfirmed(false);
      }
    } catch (error) {
      setLocalError(error.message);
    }
  };
  const submit = async (event) => {
    event.preventDefault();
    setLocalError("");
    if (rightsChoice !== "block" && !rightsConfirmed) {
      setLocalError("请先明确确认本次配股处理选择。");
      return;
    }
    try {
      const parsed = parseObject(protocol, "滚动研究协议");
      await enqueue("/rolling-research", {
        snapshot_id: snapshotId,
        protocol: {
          ...parsed,
          statistics: {
            ...(parsed.statistics || {}),
            time_series_assumptions_confirmed: confirmed,
          },
        },
      });
    } catch (error) {
      setLocalError(error.message);
    }
  };
  return (
    <>
      <Heading
        eyebrow="ROLLING OUTER TEST"
        title="先选规则，再看未参与选择的年份。"
      >
        每折使用三年历史、一年调参、一年外层测试。选择规则与候选家族在运行前冻结。
      </Heading>
      <Help>
        固定规则的三年训练区间只核验与预热。通用因子可在训练期拟合填缺、标准化和分位阈值，之后冻结；调参年只选择已登记参数，测试年只应用冻结规则。调参结果同分时按网格顺序选择。年度独立测试用于统计；跨年连续账户另行保存资金延续、模型切换与实际成本。
      </Help>
      <Help>
        <TermLabel termId="python_rolling">Python 固定规则滚动</TermLabel>
        ：经确认可信的 Python 策略可登记有限 parameters/参数名 网格，以及明确的
        history_window 和
        warmup；不会调用训练接口。独立账户重新创建策略实例，连续账户仅在模型定义改变时更换实例并延续资金。它可以与真正进行
        train_only 拟合的通用因子共同登记。
      </Help>
      <Panel title="生成完整单因子与成对家族">
        <p className="muted">
          沿用下方协议的证券权重与家族标识，基线设为每日恢复固定权重。生成全部单因子、全部两两组合以及加入或移除关系；两因子组合要求两个条件同时满足。生成后可检查完整协议，再决定执行。
        </p>
        <div className="form-grid">
          <Field label="因子候选输入方式">
            <select
              value={factorMode}
              onChange={(event) => setFactorMode(event.target.value)}
            >
              <option value="moving_average">均线固定规则</option>
              <option value="generic">通用因子与训练处理</option>
            </select>
          </Field>
          {factorMode === "moving_average" && (
            <Field label="均线窗口列表（逗号分隔）">
              <input
                value={factorWindows}
                onChange={(event) => setFactorWindows(event.target.value)}
                placeholder="5, 20"
              />
            </Field>
          )}
          <div className="field">
            <span>支持范围</span>
            <p className="small muted">
              每次 1 至 7
              个因子。通用因子支持价格字段、动量、均线偏离、波动率、量比和已确认可信的
              Python。生成会替换下方基线、候选、训练模式和加入/移除关系。
            </p>
          </div>
        </div>
        {factorMode === "generic" && (
          <>
            <Field label="通用因子候选（JSON）">
              <textarea
                rows={18}
                className="code-editor"
                spellCheck={false}
                value={factorSpecs}
                onChange={(event) => setFactorSpecs(event.target.value)}
              />
            </Field>
            <p className="small muted">
              示例把 20
              日动量按训练期均值与标准差转换，再用训练期中位阈值判断；另一因子比较当日成交股数与此前
              5
              个观察值的均值。所有数字是可修改的开发样例，不代表有效的投资参数。
            </p>
          </>
        )}
        <div className="form-footer">
          <span className="small muted">
            这里生成预登记家族，不筛掉表现不利的候选。
          </span>
          <Button kind="secondary" disabled={busy} onClick={generateFamily}>
            生成并载入完整家族
          </Button>
        </div>
      </Panel>
      <div className="editor-layout">
        <Panel title="冻结滚动研究协议">
          <form onSubmit={submit}>
            <Field label="滚动研究数据快照">
              <select
                required
                value={snapshotId}
                onChange={(event) => {
                  setSnapshotId(event.target.value);
                  setConfirmed(false);
                }}
              >
                <option value="">选择完整快照</option>
                {state.snapshots.map((item) => (
                  <option key={item.id} value={item.id}>
                    {short(item.id)} ·{" "}
                    {evidenceLabels[item.evidence] || item.evidence}
                  </option>
                ))}
              </select>
            </Field>
            {snapshot && (
              <div className="actions">
                <Badge evidence={snapshot.evidence} />
                <span className="small muted">
                  {coverageText(snapshot.coverage)}
                </span>
              </div>
            )}
            <RollingPolicyFields
              protocol={protocol}
              disabled={busy}
              onChange={(value) => {
                setProtocol(value);
                setConfirmed(false);
              }}
            />
            <Field label="候选、费用、选择规则与预算（JSON）">
              <textarea
                rows={29}
                className="code-editor"
                spellCheck={false}
                value={protocol}
                onChange={(event) => {
                  setProtocol(event.target.value);
                  setConfirmed(false);
                }}
              />
            </Field>
            <p className="small muted">
              此模板中的 DEMO
              证券只适用于合成快照。用于其他快照前须改为对应的稳定证券身份，并核对费用、参数候选及完整研究家族。所有实际参数与预算随运行保存。
            </p>
            <p className="small muted">
              <TermLabel termId="rights_issue">配股选择</TermLabel>位于
              execution.corporate_action_policy.rights_issue。默认
              block：实际享有权益时先停止；decline：主动放弃；subscribe_all_or_block：全额认购，钱不够就停止。修改后请在提交前明确核对其权益与现金后果。
            </p>
            <p className="small muted">
              生成器登记的加入/移除关系只用于固定参数、相同权重与再平衡规则的单一变化。如果随后为候选增加调参网格，须清空
              ablation_edges 后作为普通滚动比较，不能继续称为单因子消融。
            </p>
            <label className="checkbox assumption">
              <input
                type="checkbox"
                checked={confirmed}
                onChange={(event) => setConfirmed(event.target.checked)}
              />
              <span>
                已确认本批外层日收益适合所声明的时间序列统计假设；此确认不保证假设成立。
              </span>
            </label>
            <RightsIssueAcknowledgment
              choice={rightsChoice}
              checked={rightsConfirmed}
              onChange={setRightsConfirmed}
            />
            {!confirmed && (
              <p className="small muted">
                未确认会保留流程结果，但阻断正式显著性结论。
              </p>
            )}
            {localError && <Help danger>{localError}</Help>}
            <div className="form-footer">
              <span className="small muted">合成快照仅供开发验证</span>
              <Button
                type="submit"
                disabled={
                  busy ||
                  !snapshotId ||
                  (rightsChoice !== "block" && !rightsConfirmed)
                }
              >
                冻结并执行滚动研究
              </Button>
            </div>
          </form>
        </Panel>
        <Panel title="这次运行必须留下什么">
          <div className="gate-list">
            <div>
              <span>01</span>
              <div>
                <h3>每折边界与隔离</h3>
                <p>
                  记录训练、调参与外层测试日期；跨边界和尚未成熟的标签不能进入前一组。
                </p>
              </div>
            </div>
            <div>
              <span>02</span>
              <div>
                <h3>完整参数试验</h3>
                <p>
                  保留各候选的调参账户与选择理由。测试年收益不能用于挑参数。
                </p>
              </div>
            </div>
            <div>
              <span>03</span>
              <div>
                <h3>外层账户与共同检验</h3>
                <p>
                  每个测试年从相同初始条件运行基线和候选，保留账本。所有候选共享日期抽样并一次校正。
                </p>
              </div>
            </div>
          </div>
          <div className="model-note">
            完整年份从 2012 年开始时，首个外层测试年为 2016 年。
            <br />
            <span>
              完整合成日历能验证流程，不能证明真实市场日历和数据覆盖已验收。
            </span>
          </div>
        </Panel>
      </div>
      <Panel title="已保存的滚动研究">
        <Table
          rows={state.runs.filter(
            (item) => (item.run_kind || item.kind) === "rolling",
          )}
          empty="尚未保存滚动研究。"
          columns={[
            {
              key: "id",
              label: "滚动研究编号",
              render: (value) => (
                <button
                  className="table-link mono"
                  onClick={() => viewRun(value)}
                >
                  {short(value)}
                </button>
              ),
            },
            {
              key: "status",
              label: "状态",
              render: (value) => <Badge status={value} />,
            },
            { key: "created_at", label: "创建时间", render: formatTime },
          ]}
        />
      </Panel>
    </>
  );
}
function AccountResearch({ state, busy, enqueue, viewRun }) {
  const runs = state.runs.filter(
    (r) => (r.run_kind || r.kind) === "backtest" && isSuccessful(r.status),
  );
  const [baseline, setBaseline] = useState("");
  const [candidates, setCandidates] = useState([]);
  const [confirmed, setConfirmed] = useState(false);
  const [protocol, setProtocol] = useState(
    JSON.stringify(
      {
        alpha: 0.05,
        bootstrap_samples: 9999,
        block_length: 20,
        sensitivity_blocks: [10, 40],
        seed: 20261004,
        min_observations: 252,
      },
      null,
      2,
    ),
  );
  const [localError, setLocalError] = useState("");
  const title = (r) =>
    `${state.strategies.find((s) => s.id === r.strategy_id)?.name || "回测"} · ${short(r.id)}`;
  const submit = async (e) => {
    e.preventDefault();
    setLocalError("");
    try {
      await enqueue("/research", {
        baseline_run_id: baseline,
        candidate_run_ids: candidates,
        protocol: {
          ...parseObject(protocol, "研究协议"),
          candidate_family: candidates,
          time_series_assumptions_confirmed: confirmed,
        },
      });
    } catch (err) {
      setLocalError(err.message);
    }
  };
  return (
    <>
      <Heading
        eyebrow="FACTOR INCREMENTAL VALUE"
        title="新增因子，是否带来增量价值？"
      >
        先冻结候选家族与检验方式，再比较税费后的日账户收益。
      </Heading>
      <Help>
        正式检验只回答“候选相对基线的日账户收益均值是否大于零”。胜率、夏普和回撤不共享这个
        p 值；历史回溯也不等于未来保证。
      </Help>
      <div className="editor-layout">
        <Panel title="冻结一批研究">
          <form onSubmit={submit}>
            <Field label="基线回测">
              <select
                required
                value={baseline}
                onChange={(e) => {
                  setBaseline(e.target.value);
                  setCandidates((c) => c.filter((id) => id !== e.target.value));
                  setConfirmed(false);
                }}
              >
                <option value="">选择已完成的基线</option>
                {runs.map((r) => (
                  <option key={r.id} value={r.id}>
                    {title(r)}
                  </option>
                ))}
              </select>
            </Field>
            <div className="field">
              <span>
                <TermLabel>完整候选家族</TermLabel>
              </span>
              <div className="check-list">
                {runs
                  .filter((r) => r.id !== baseline)
                  .map((r) => (
                    <label key={r.id} className="checkbox">
                      <input
                        type="checkbox"
                        checked={candidates.includes(r.id)}
                        onChange={(e) => {
                          setCandidates((c) =>
                            e.target.checked
                              ? [...c, r.id]
                              : c.filter((x) => x !== r.id),
                          );
                          setConfirmed(false);
                        }}
                      />
                      <span>{title(r)}</span>
                    </label>
                  ))}
                {!runs.length && (
                  <p className="muted">
                    至少需要两次已完成回测，并使用可比较的共同日期。
                  </p>
                )}
              </div>
              <small>
                包括加入、移除、单因子与组合候选，不在看到结果后删除不利候选。
              </small>
            </div>
            <Field label="统计检验协议（JSON）">
              <textarea
                rows={13}
                className="code-editor"
                spellCheck={false}
                value={protocol}
                onChange={(e) => {
                  setProtocol(e.target.value);
                  setConfirmed(false);
                }}
              />
            </Field>
            <label className="checkbox assumption">
              <input
                type="checkbox"
                checked={confirmed}
                onChange={(e) => setConfirmed(e.target.checked)}
              />
              <span>
                已确认本批收益序列适合所声明的平稳性假设；此确认不保证假设成立。
              </span>
            </label>
            {!confirmed && (
              <p className="muted small">
                未确认时，后端会阻断正式显著性判断。
              </p>
            )}
            {localError && <Help danger>{localError}</Help>}
            <div className="form-footer">
              <span className="small muted">
                已选 {candidates.length} 个候选
              </span>
              <Button
                type="submit"
                disabled={busy || !baseline || !candidates.length}
              >
                冻结并提交研究
              </Button>
            </div>
          </form>
        </Panel>
        <Panel title="检验的边界" eyebrow="PRE-REGISTERED PROTOCOL">
          <div className="gate-list">
            <div>
              <span>01</span>
              <div>
                <h3>联合按日期抽样</h3>
                <p>中心化收益差；Stationary Bootstrap；单侧检验与加一修正。</p>
              </div>
            </div>
            <div>
              <span>02</span>
              <div>
                <h3>完整家族一次校正</h3>
                <p>
                  Holm 校正。默认 9,999 次抽样、20 日块长，并报告 10 / 40
                  日敏感性。
                </p>
              </div>
            </div>
            <div>
              <span>03</span>
              <div>
                <h3>不足就停止判断</h3>
                <p>
                  日期缺失、样本不足、退化序列或不满足账户条件时，报告阻断原因。
                </p>
              </div>
            </div>
          </div>
          <div className="model-note">
            当前比较所选账户的共同日期
            <br />
            <span>
              此入口直接比较已完成账户。需要按“三年历史、一年调参、一年测试”选择参数时，使用上方独立滚动研究入口。
            </span>
          </div>
        </Panel>
      </div>
      <Panel title="历史研究">
        <Table
          rows={state.runs.filter((r) => (r.run_kind || r.kind) === "research")}
          empty="尚未保存因子研究。"
          columns={[
            {
              key: "id",
              label: "研究编号",
              render: (v) => (
                <button className="table-link mono" onClick={() => viewRun(v)}>
                  {short(v)}
                </button>
              ),
            },
            {
              key: "status",
              label: "状态",
              render: (v) => <Badge status={v} />,
            },
            { key: "created_at", label: "创建时间", render: formatTime },
          ]}
        />
      </Panel>
    </>
  );
}
const regimeTemplate = [
  {
    id: "example-not-real-policy",
    label: "事后解释示例，不是历史事实",
    start_at: "2024-01-01T00:00:00+08:00",
    published_at: "2024-01-02T09:00:00+08:00",
    recorded_at: "2026-10-04T12:00:00+08:00",
    confirmed_at: "2026-10-04T12:00:00+08:00",
    end_at: "2024-06-01T00:00:00+08:00",
    end_published_at: "2024-06-02T09:00:00+08:00",
    source: "请填写可核对的原始政策文件与发布时间；本行为虚构示例",
  },
];
function Macro({ state, busy, post, enqueue, viewRun }) {
  const [name, setName] = useState("宏观周期草稿");
  const [kind, setKind] = useState("retrospective");
  const [regimes, setRegimes] = useState(
    JSON.stringify(regimeTemplate, null, 2),
  );
  const [localError, setLocalError] = useState("");
  const submit = async (e) => {
    e.preventDefault();
    try {
      setLocalError("");
      await post(
        "/macros",
        { name, label_kind: kind, regimes: parseArray(regimes, "宏观周期") },
        "宏观版本已保存。标签资格和公开时间仍需按证据核对。",
      );
    } catch (err) {
      setLocalError(err.message);
    }
  };
  return (
    <>
      <Heading eyebrow="MACRO REGIMES" title="给周期一个可核查的时间坐标。">
        分别记录公开、实际记录与人工确认时间。周期识别算法等待明确输入，不临时发明。
      </Heading>
      <div className="editor-layout">
        <Panel title="导入与确认周期">
          <form onSubmit={submit}>
            <div className="form-grid">
              <Field label="版本名称">
                <input
                  required
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              </Field>
              <Field label="标签类型">
                <select value={kind} onChange={(e) => setKind(e.target.value)}>
                  <option value="retrospective">事后划分 · 历史解释</option>
                  <option value="replayable">
                    当时信息可重放 · 有限历史研究
                  </option>
                  <option value="recorded">系统实际记录 · 前瞻观察</option>
                </select>
              </Field>
              <Field
                label="周期记录（JSON 数组）"
                wide
                hint="每个周期保存起止日期、依据链接、公开时间、记录时间与确认时间。样例内容必须替换为实际证据。"
              >
                <textarea
                  rows={19}
                  className="code-editor"
                  spellCheck={false}
                  required
                  value={regimes}
                  onChange={(e) => setRegimes(e.target.value)}
                />
              </Field>
            </div>
            {kind === "retrospective" && (
              <Help>
                事后周期用于解释历史，不能作为当时的交易信号。历史策略也不能读取未来周期终点。
              </Help>
            )}
            {localError && <Help danger>{localError}</Help>}
            <div className="form-footer">
              <Button
                kind="text"
                type="button"
                icon="download"
                onClick={() =>
                  downloadJSON("macro-regime-template.json", regimeTemplate)
                }
              >
                下载输入模板
              </Button>
              <Button type="submit" disabled={busy}>
                确认并保存新版本
              </Button>
            </div>
          </form>
        </Panel>
        <Panel title="宏观版本记录">
          {state.macro_versions.length ? (
            <div className="version-list">
              {state.macro_versions.map((v) => (
                <div className="version-item" key={v.id}>
                  <h3>{v.name}</h3>
                  <p>
                    {v.label_kind === "retrospective"
                      ? "事后标签"
                      : v.label_kind === "replayable"
                        ? "可重放规则"
                        : "前瞻记录"}
                  </p>
                  <small>{formatTime(v.created_at)}</small>
                  <Detail value={v} />
                </div>
              ))}
            </div>
          ) : (
            <Empty title="尚无宏观证据版本">
              保存时保留原始依据，修订只新增版本。
            </Empty>
          )}
          <div className="model-note">
            叠加研究需四组可比实验
            <br />
            <span>
              基础策略、仅切换因子、仅调仓位、二者同时。当前未提供这四组账户运行时，不输出宏观增量结论。
            </span>
          </div>
        </Panel>
      </div>
      <MacroExperiment
        state={state}
        busy={busy}
        enqueue={enqueue}
        viewRun={viewRun}
      />
    </>
  );
}
function MacroExperiment({ state, busy, enqueue, viewRun }) {
  const [strategyId, setStrategyId] = useState(state.strategies[0]?.id || "");
  const [snapshotId, setSnapshotId] = useState(state.snapshots[0]?.id || "");
  const [macroId, setMacroId] = useState("");
  const [error, setError] = useState("");
  const [rightsConfirmed, setRightsConfirmed] = useState(false);
  const selectedMacro = state.macro_versions.find((v) => v.id === macroId);
  const selectedSnapshot = state.snapshots.find((v) => v.id === snapshotId);
  const [parameters, setParameters] = useState(
    JSON.stringify(
      {
        initial_cash: "1000000",
        commission_rate: "0.0003",
        minimum_commission: "5",
        slippage_bps: "10",
        max_participation: "0.01",
        corporate_action_policy: { rights_issue: "block" },
      },
      null,
      2,
    ),
  );
  const [policy, setPolicy] = useState(
    JSON.stringify(
      {
        selection: "latest_visible_start",
        no_visible_regime: "cash",
        strategy_by_label: {},
        exposure_by_label: {},
      },
      null,
      2,
    ),
  );
  const rightsChoice = rightsChoiceFromJson(parameters);
  useEffect(
    () => setRightsConfirmed(false),
    [parameters, policy, strategyId, snapshotId, macroId],
  );
  const neutralTemplate = () => {
    const strategy = state.strategies.find((v) => v.id === strategyId)?.spec
      ?.strategy;
    const labels = [
      ...new Set((selectedMacro?.regimes || []).map((r) => r.label)),
    ];
    if (!strategy || !labels.length) {
      setError("请先选择基础策略和含周期记录的宏观版本。");
      return;
    }
    setError("");
    setPolicy(
      JSON.stringify(
        {
          selection: "latest_visible_start",
          no_visible_regime: "cash",
          strategy_by_label: Object.fromEntries(
            labels.map((label) => [label, strategy]),
          ),
          exposure_by_label: Object.fromEntries(
            labels.map((label) => [label, "1"]),
          ),
        },
        null,
        2,
      ),
    );
  };
  const submit = async (e) => {
    e.preventDefault();
    setError("");
    if (rightsChoice !== "block" && !rightsConfirmed) {
      setError("请先明确确认本次配股处理选择。");
      return;
    }
    try {
      await enqueue("/macro-research", {
        strategy_id: strategyId,
        snapshot_id: snapshotId,
        macro_id: macroId,
        parameters: parseObject(parameters, "宏观账户参数"),
        policy: parseObject(policy, "宏观叠加规则"),
      });
    } catch (err) {
      setError(err.message);
    }
  };
  return (
    <>
      <Panel title="四组账户叠加研究" eyebrow="MACRO OVERLAY COMPARISON">
        <form onSubmit={submit}>
          <div className="form-grid">
            <Field label="基础策略版本">
              <select
                required
                value={strategyId}
                onChange={(e) => setStrategyId(e.target.value)}
              >
                <option value="">选择策略</option>
                {state.strategies.map((v) => (
                  <option key={v.id} value={v.id}>
                    {v.name} · {short(v.id)}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="数据快照">
              <select
                required
                value={snapshotId}
                onChange={(e) => setSnapshotId(e.target.value)}
              >
                <option value="">选择快照</option>
                {state.snapshots.map((v) => (
                  <option key={v.id} value={v.id}>
                    {evidenceLabels[v.evidence]} · {short(v.id)}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="宏观版本">
              <select
                required
                value={macroId}
                onChange={(e) => setMacroId(e.target.value)}
              >
                <option value="">选择宏观版本</option>
                {state.macro_versions.map((v) => (
                  <option key={v.id} value={v.id}>
                    {v.name} ·{" "}
                    {v.label_kind === "retrospective"
                      ? "事后解释"
                      : v.label_kind === "replayable"
                        ? "规则重放"
                        : "实际记录"}
                  </option>
                ))}
              </select>
            </Field>
            <div className="field">
              <span>
                <TermLabel>实际数据覆盖</TermLabel>
              </span>
              <p className="muted small">
                {coverageText(selectedSnapshot?.coverage)}
              </p>
              {selectedSnapshot && (
                <Badge evidence={selectedSnapshot.evidence} />
              )}
            </div>
            <Field
              label="账户参数（JSON，可配置样例假设）"
              hint="corporate_action_policy.rights_issue 默认 block（实际配股权益出现时停止）；decline 表示主动放弃；subscribe_all_or_block 表示全额认购，钱不够就停止。后两项需在提交前明确确认其后果。"
            >
              <textarea
                className="code-editor"
                rows={16}
                value={parameters}
                spellCheck={false}
                onChange={(e) => setParameters(e.target.value)}
                required
              />
            </Field>
            <Field
              label="标签对应的策略与仓位表（JSON）"
              hint="必须覆盖全部标签。无可见周期时明确选择 base、cash 或 block；系统不替你判断政策方向。"
            >
              <textarea
                className="code-editor"
                rows={16}
                value={policy}
                spellCheck={false}
                onChange={(e) => setPolicy(e.target.value)}
                required
              />
            </Field>
          </div>
          <Button kind="text" type="button" onClick={neutralTemplate}>
            把基础策略复制到各标签，生成中性映射草稿
          </Button>
          <p className="muted small">
            中性草稿使用基础策略和 100%
            仓位系数，仅提供可编辑格式，不代表因子切换或真实政策判断。
          </p>
          {selectedMacro?.label_kind === "retrospective" && (
            <Help danger>
              该版本属于事后解释，不能进入当时信号研究。请选择具备冻结规则与证据的可重放版本，或实际记录版本。
            </Help>
          )}
          {selectedMacro?.label_kind === "replayable" && (
            <Help>
              可重放版本必须为每个周期提供 rule_version 和
              input_evidence。今天写下的解释不能自动取得历史信号资格。
            </Help>
          )}
          {error && <Help danger>{error}</Help>}
          <RightsIssueAcknowledgment
            choice={rightsChoice}
            checked={rightsConfirmed}
            onChange={setRightsConfirmed}
          />
          <div className="form-footer">
            <span className="small muted">
              基础 / 因子切换 / 仓位调整 / 两者同时
            </span>
            <Button
              type="submit"
              disabled={
                busy ||
                !strategyId ||
                !snapshotId ||
                !macroId ||
                (rightsChoice !== "block" && !rightsConfirmed) ||
                selectedMacro?.label_kind === "retrospective"
              }
            >
              提交四组比较
            </Button>
          </div>
        </form>
      </Panel>
      <Panel title="宏观研究记录">
        <Table
          rows={state.runs.filter(
            (r) => (r.run_kind || r.kind) === "macro_compare",
          )}
          empty="尚无四组账户比较。独立周期数量与逐周期贡献会随结果保存。"
          columns={[
            {
              key: "id",
              label: "研究编号",
              render: (v) => (
                <button className="table-link mono" onClick={() => viewRun(v)}>
                  {short(v)}
                </button>
              ),
            },
            {
              key: "status",
              label: "状态",
              render: (v) => <Badge status={v} />,
            },
            { key: "created_at", label: "创建时间", render: formatTime },
          ]}
        />
      </Panel>
    </>
  );
}
function Daily({ state, busy, post, enqueue, viewTask }) {
  return (
    <>
      <Heading eyebrow="DAILY RESEARCH" title="积累证据，保留每一次尝试。">
        任务记录包括成功、失败、无交易与未成熟样本；候选经人工采用才创建新策略版本。
      </Heading>
      <div className="metrics-grid">
        <Metric
          label="定时运行"
          value={state.capabilities.schedule?.enabled ? "已启用" : "未启用"}
          sub="默认北京时间 21:30"
        />
        <Metric
          label="云端付费 AI"
          value={state.capabilities.ai?.enabled ? "仅手动可用" : "未启用"}
          sub="仅本轮限定用途与累计预算"
        />
        <Metric
          label="候选上限"
          value={state.settings.max_candidates ?? 10}
          sub="每日，组合深度不超过 2"
        />
        <Metric label="单任务上限" value="60 分钟" sub="超时记录未完成" />
      </div>
      <Help>
        {state.capabilities.schedule?.reason ||
          "自动调度默认关闭。只有权限、数据覆盖、质量检查与研究规格均就绪后，才具备启用条件。当前页面不会承诺全市场每日自动研究已通过验收。"}
      </Help>
      <DailyPlan state={state} busy={busy} post={post} enqueue={enqueue} />
      <Panel
        title="持久任务队列"
        aside={
          <span className="muted small">点击任务查看原始结果、错误或取消</span>
        }
      >
        <TaskTable tasks={state.tasks} viewTask={viewTask} />
      </Panel>
      <Panel title="等待人工采用的候选">
        {state.candidates.length ? (
          <div className="candidate-grid">
            {state.candidates.map((c) => (
              <article className="candidate" key={c.id}>
                <div className="actions">
                  <Badge evidence={c.evidence} />
                  <span className="mono small muted">{short(c.id)}</span>
                </div>
                <h3>{c.name || "研究候选"}</h3>
                <p>{c.description || "请检查完整研究记录后再决定是否采用。"}</p>
                <AdoptionAssessment assessment={c.adoption_assessment} />
                <Detail value={c} />
                <Button
                  disabled={
                    busy ||
                    c.status === "adopted" ||
                    state.strategies.some((s) => s.candidate_id === c.id)
                  }
                  onClick={() =>
                    post(
                      `/candidates/${encodeURIComponent(c.id)}/adopt`,
                      {},
                      "候选已采用并创建新策略版本。",
                    )
                  }
                >
                  {c.status === "adopted" ||
                  state.strategies.some((s) => s.candidate_id === c.id)
                    ? "已采用"
                    : "人工采用为新版本"}
                </Button>
              </article>
            ))}
          </div>
        ) : (
          <Empty title="尚无待采用候选" icon="layers">
            研究完成不代表自动采用。没有增量证据也可以是有效的研究结果。
          </Empty>
        )}
      </Panel>
    </>
  );
}
function DailyPlan({ state, busy, post, enqueue }) {
  const current = state.settings.daily_plan || {};
  const [baseline, setBaseline] = useState(current.baseline_strategy_id || "");
  const [candidates, setCandidates] = useState(
    current.candidate_strategy_ids || [],
  );
  const [family, setFamily] = useState(current.family_id || "开发演示家族");
  const [confirmed, setConfirmed] = useState(false);
  const [adoptionCriteria, setAdoptionCriteria] = useState(
    current.adoption_criteria || {},
  );
  const [parameters, setParameters] = useState(
    JSON.stringify(
      current.parameters || {
        initial_cash: "1000000",
        commission_rate: "0.0003",
        minimum_commission: "5",
        slippage_bps: "10",
        max_participation: "0.01",
        corporate_action_policy: { rights_issue: "block" },
      },
      null,
      2,
    ),
  );
  const [dataUpdate, setDataUpdate] = useState(
    JSON.stringify(current.data_update || { enabled: false }, null, 2),
  );
  const [snapshot, setSnapshot] = useState(state.snapshots[0]?.id || "");
  const [day, setDay] = useState(state.snapshots[0]?.coverage?.end_date || "");
  const [development, setDevelopment] = useState(true);
  const [error, setError] = useState("");
  const [templateResult, setTemplateResult] = useState(null);
  const save = async (e) => {
    e.preventDefault();
    setError("");
    try {
      await post(
        "/settings",
        {
          daily_plan: {
            baseline_strategy_id: baseline,
            candidate_strategy_ids: candidates,
            parameters: parseObject(parameters, "每日账户参数"),
            data_update: parseObject(dataUpdate, "每日原始数据更新"),
            adoption_criteria: adoptionCriteria,
            family_id: family,
            confirmed,
          },
        },
        "每日有限研究计划已保存；定时运行仍保持关闭。",
      );
    } catch (err) {
      setError(err.message);
    }
  };
  return (
    <Panel title="每日有限研究计划" eyebrow="FROZEN DAILY PLAN">
      <div className="two-columns">
        <form onSubmit={save}>
          <Field
            label="试验家族名称"
            hint="持续记录同一家族所有尝试，不通过更换日期来重置多重检验。"
          >
            <input
              required
              maxLength={128}
              value={family}
              onChange={(e) => {
                setFamily(e.target.value);
                setConfirmed(false);
              }}
            />
          </Field>
          <Field label="每日观察的基线策略">
            <select
              required
              value={baseline}
              onChange={(e) => {
                setBaseline(e.target.value);
                setCandidates((c) => c.filter((id) => id !== e.target.value));
                setConfirmed(false);
              }}
            >
              <option value="">选择基线策略</option>
              {state.strategies.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name} · {short(s.id)}
                </option>
              ))}
            </select>
          </Field>
          <div className="field">
            <TermLabel>有限候选策略集合</TermLabel>
            <div className="check-list">
              {state.strategies
                .filter((s) => s.id !== baseline)
                .map((s) => (
                  <label className="checkbox" key={s.id}>
                    <input
                      type="checkbox"
                      checked={candidates.includes(s.id)}
                      onChange={(e) => {
                        setCandidates((c) =>
                          e.target.checked
                            ? [...c, s.id]
                            : c.filter((id) => id !== s.id),
                        );
                        setConfirmed(false);
                      }}
                    />
                    <span>
                      {s.name} · {short(s.id)}
                    </span>
                  </label>
                ))}
            </div>
          </div>
          <Field
            label="每日账户参数（JSON）"
            hint="结束日期由本次触发日决定，请勿填写 end_date。corporate_action_policy.rights_issue 默认 block（实际配股权益出现时停止）；decline 为主动放弃；subscribe_all_or_block 为全额认购，钱不够就停止。保存前应核对这项预先选择。"
          >
            <textarea
              className="code-editor"
              rows={9}
              value={parameters}
              onChange={(e) => {
                setParameters(e.target.value);
                setConfirmed(false);
              }}
            />
          </Field>
          <Field
            label="每日原始数据更新（JSON，默认关闭）"
            hint="开启时必须明确 benchmark_codes 与 max_requests（1 至 500）；用 evidence_pack_id 指定本机已审查的证据包，base_collection_ids 指定需要合并的历史原始集合。增量采集后逐项核验，只有新快照发布成功才继续研究；缺口会保存报告并停止。合成开发模式不会联网更新。"
          >
            <textarea
              className="code-editor"
              rows={6}
              spellCheck={false}
              value={dataUpdate}
              onChange={(event) => {
                setDataUpdate(event.target.value);
                setConfirmed(false);
              }}
            />
          </Field>
          <h3>
            <TermLabel termId="adoption_criteria">每日采用门槛</TermLabel>
          </h3>
          <p className="small muted">
            对本次每日探索账户与基线作数值比较，不代表滚动外层验证。全部留空表示未登记，候选仍须人工采用。
          </p>
          <AdoptionCriteriaFields
            value={adoptionCriteria}
            disabled={busy}
            onChange={(value) => {
              setAdoptionCriteria(value);
              setConfirmed(false);
            }}
          />
          <label className="checkbox assumption">
            <input
              type="checkbox"
              checked={confirmed}
              onChange={(e) => setConfirmed(e.target.checked)}
            />
            <span>
              已确认本家族的基线、完整候选、账户假设、配股处理选择与采用门槛。每日观察不等于新的独立显著性证据。
            </span>
          </label>
          {error && <Help danger>{error}</Help>}
          <Button
            type="submit"
            disabled={busy || !confirmed || !baseline || !candidates.length}
          >
            保存有限研究计划
          </Button>
        </form>
        <div>
          <h3>手动执行同一条每日流程</h3>
          <p className="body-copy">
            先保存左侧计划。系统在指定快照中检查覆盖和成熟日期，再运行冻结候选；新候选不会自动采用。
          </p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              enqueue("/daily", {
                date: day,
                snapshot_id: snapshot,
                development_mode: development,
              });
            }}
          >
            <Field label="本次使用的快照">
              <select
                required
                value={snapshot}
                onChange={(e) => {
                  setSnapshot(e.target.value);
                  const chosen = state.snapshots.find(
                    (s) => s.id === e.target.value,
                  );
                  setDay(chosen?.coverage?.end_date || "");
                }}
              >
                <option value="">选择数据快照</option>
                {state.snapshots.map((s) => (
                  <option key={s.id} value={s.id}>
                    {evidenceLabels[s.evidence]} · {short(s.id)}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="本次研究日期">
              <input
                type="date"
                required
                value={day}
                onChange={(e) => setDay(e.target.value)}
              />
            </Field>
            <label className="checkbox assumption">
              <input
                type="checkbox"
                checked={development}
                onChange={(e) => setDevelopment(e.target.checked)}
              />
              <span>合成开发模式：仅验证流程，不形成真实市场结论。</span>
            </label>
            <Button
              type="submit"
              disabled={
                busy ||
                !snapshot ||
                !day ||
                !state.settings.daily_plan ||
                (development &&
                  state.settings.daily_plan?.data_update?.enabled === true)
              }
            >
              执行本日有限研究
            </Button>
            {development &&
              state.settings.daily_plan?.data_update?.enabled === true && (
                <Help danger>
                  已保存计划要求真实原始数据更新，不能用合成开发模式执行。请先明确本次计划与模式。
                </Help>
              )}
          </form>
          <div className="model-note">
            生成定时配置不等于启用
            <br />
            <span>
              默认北京时间
              21:30。安装和启用须在数据、质量与恢复验收完成后另行安排。
            </span>
          </div>
          <Button
            kind="text"
            type="button"
            disabled={busy}
            onClick={async () => {
              const result = await post(
                "/schedules/template",
                {},
                "定时配置模板已生成，尚未安装或启用。",
              );
              if (result) setTemplateResult(result);
            }}
          >
            生成未启用的定时配置模板
          </Button>
          {templateResult && (
            <Detail title="定时模板位置与说明" value={templateResult} />
          )}
          <ScheduleControls state={state} busy={busy} post={post} />
        </div>
      </div>
    </Panel>
  );
}
function ScheduleControls({ state, busy, post }) {
  const [confirmed, setConfirmed] = useState(false);
  const [result, setResult] = useState(null);
  const enabled = state.capabilities.schedule?.enabled === true;
  const eligible =
    state.settings.daily_plan?.confirmed === true &&
    state.snapshots.some(
      (snapshot) =>
        snapshot.evidence === "verified" &&
        snapshot.quality?.complete === true &&
        snapshot.quality?.validated_contracts?.includes("calendar"),
    );
  return (
    <div className="collection-resume">
      <h3>定时运行开关</h3>
      <p className="small muted">
        当前{enabled ? "已启用" : "保持关闭"}。启用会在本机登记北京时间 21:30
        的每日任务；服务仍会复核完整真实快照、沪深北日历、每日计划和系统时区。
      </p>
      {!enabled && (
        <>
          <label className="checkbox">
            <input
              type="checkbox"
              disabled={!eligible || busy}
              checked={confirmed}
              onChange={(event) => setConfirmed(event.target.checked)}
            />
            <span>我明确请求在本机启用定时运行。</span>
          </label>
          {!eligible && (
            <p className="small muted">
              尚缺已验收的完整真实快照与交易日历，或尚未确认每日计划；当前不能启用。
            </p>
          )}
        </>
      )}
      <Button
        type="button"
        kind="secondary"
        disabled={busy || (!enabled && (!eligible || !confirmed))}
        onClick={async () => {
          const response = await post(
            enabled ? "/schedules/deactivate" : "/schedules/activate",
            enabled ? {} : { confirmed: true },
            null,
          );
          if (response) {
            setResult(response);
            setConfirmed(false);
          }
        }}
      >
        {enabled ? "停止本机定时运行" : "确认并启用本机定时运行"}
      </Button>
      {result && (
        <>
          <p>
            <Badge status={result.status} />{" "}
            {result.message || result.reason || "请求结果已保存。"}
          </p>
          <Detail title="调度请求完整结果" value={result} />
        </>
      )}
    </div>
  );
}
function Settings({ state, busy, post, enqueue, viewTask }) {
  const [token, setToken] = useState("");
  const [path, setPath] = useState("");
  const tushare = state.capabilities.tushare || {};
  const environment = state.environment || {};
  const saveToken = async (e) => {
    e.preventDefault();
    const candidate = token;
    setToken("");
    await post(
      "/credentials/tushare",
      { token: candidate },
      "候选凭据已验证并安全保存。各接口状态见能力矩阵。",
    );
  };
  return (
    <>
      <Heading eyebrow="CONNECTIONS & WORKSPACE" title="本机连接，明确权限。">
        研究资料、应用和凭据分别管理。迁移后重新配置凭据，定时运行默认关闭。
      </Heading>
      <div className="two-columns">
        <Panel
          title="Tushare Pro"
          aside={<Badge status={tushare.status || "unverified"} />}
        >
          <div className="connection-state">
            <span
              className={`connection-logo ${tushare.configured ? "ready" : ""}`}
            >
              T
            </span>
            <div>
              <h3>{tushare.configured ? "已配置本地凭据" : "尚未配置凭据"}</h3>
              <p>存在凭据不等于接口获准，也不等于数据完整。</p>
            </div>
          </div>
          <form onSubmit={saveToken}>
            {state.workspace?.historical_data_mode && <Help>本期沿用已有凭据，由已登记的历史更新流程采集；此处的旧联网验证和探测已停用。</Help>}
            <Field
              label={tushare.configured ? "验证并更换 Token" : "输入 Token"}
              hint="只发送至当前本地服务验证，再保存到 macOS Keychain；网页不持久保存。"
            >
              <input
                type="password"
                autoComplete="off"
                spellCheck={false}
                required
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder="在此粘贴 Token"
              />
            </Field>
            <div className="actions">
              <Button type="submit" disabled={busy || !token.trim() || state.workspace?.historical_data_mode}>
                验证并安全保存
              </Button>
              <Button
                kind="secondary"
                type="button"
                disabled={busy || state.workspace?.historical_data_mode}
                onClick={() => enqueue("/connections/probe", {})}
              >
                逐接口检测
              </Button>
            </div>
          </form>
          <a
            className="external-link"
            href="https://tushare.pro/document/1?doc_id=39"
            target="_blank"
            rel="noopener noreferrer"
          >
            官方 Token 获取说明 ↗
          </a>
        </Panel>
        <Panel title="运行环境" eyebrow="LOCAL ENVIRONMENT">
          <dl className="environment-list">
            {[
              ["Python", environment.python],
              ["SQLite 实际运行库", environment.sqlite],
              ["系统", environment.platform],
              ["CPU 架构", environment.arch],
              [
                "运行方式",
                environment.packaged ? "应用内置运行时" : "本地开发运行时",
              ],
              ["工作区", state.workspace?.path],
            ].map(([label, value]) => (
              <div key={label}>
                <dt>
                  <TermLabel>{label}</TermLabel>
                </dt>
                <dd title={String(value || "")}>{value || "未报告"}</dd>
              </div>
            ))}
          </dl>
          {environment.checks?.length > 0 && (
            <Detail title="查看环境检查明细" value={environment.checks} />
          )}
        </Panel>
      </div>
      <AISettings state={state} busy={busy} post={post} viewTask={viewTask} />
      <Panel title="接口能力矩阵">
        {Array.isArray(tushare.interfaces) ? (
          <>
            <Table
              rows={tushare.interfaces}
              empty="尚无逐接口核验记录。点击“逐接口检测”获取实际结果。"
              columns={[
                {
                  key: "name",
                  label: "接口",
                  render: (v, r) => (
                    <span>
                      {{
                        daily: "日线行情",
                        adj_factor: "复权因子",
                        stk_limit: "涨跌停价格",
                        trade_cal: "交易日历",
                        stock_basic: "证券基本信息",
                        suspend_d: "停复牌",
                        dividend: "公司分红",
                        bse_mapping: "北交代码映射",
                        namechange: "历史名称",
                        index_daily: "指数行情",
                        daily_basic: "每日指标",
                        bak_basic: "历史基本信息",
                      }[v || r.api] || "数据接口"}
                      <small className="muted mono"> · {v || r.api}</small>
                    </span>
                  ),
                },
                {
                  key: "status",
                  label: "本次检测",
                  render: (v) => <Badge status={v} />,
                },
                { key: "row_count", label: "返回行数" },
                {
                  key: "at_limit",
                  label: "返回上限",
                  render: (v) =>
                    v === true
                      ? "触及上限 · 需继续取数"
                      : v === false
                        ? "本次未触及"
                        : "未报告",
                },
                {
                  key: "accepted",
                  label: "说明",
                  render: (v, r) =>
                    r.status === "accepted_empty"
                      ? "请求合法，空响应仍需核对覆盖"
                      : v === true
                        ? "接口已接受，覆盖另行核验"
                        : "请求未确认可用",
                },
              ]}
            />
            <Detail
              title="完整接口回执与校验摘要"
              value={tushare.last_probe || tushare.interfaces}
            />
          </>
        ) : (
          <Detail
            title="接口检测报告"
            value={tushare.interfaces || { status: "unverified" }}
          />
        )}
      </Panel>
      <div className="two-columns">
        <Panel title="导出研究数据包" eyebrow="PORTABLE EVIDENCE">
          <p className="body-copy">
            导出策略、数据快照、账本、研究规格和版本索引。数据库与引用文件在同一冻结窗口内绑定，任务完成后显示数据包路径。
          </p>
          <Help>
            导出可能等待当前写任务结束。数据包不包含
            Token、虚拟环境或已启用的调度。
          </Help>
          <Button
            icon="download"
            disabled={busy}
            onClick={() => enqueue("/migrations/export", {})}
          >
            创建可校验数据包
          </Button>
        </Panel>
        <Panel title="导入到新工作区" eyebrow="SAFE RESTORE">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              enqueue("/migrations/import", { path });
            }}
          >
            <p className="body-copy">
              先验证文件哈希、数据库完整性与引用关系，再导入全新目录。当前工作区不会被覆盖，结果中会给出新路径。
            </p>
            <Field label="本机数据包的完整路径">
              <input
                required
                value={path}
                onChange={(e) => setPath(e.target.value)}
                placeholder="/Users/你的用户名/…/研究数据包.zip"
              />
            </Field>
            <Button
              kind="secondary"
              type="submit"
              disabled={busy || !path.trim()}
            >
              校验并导入
            </Button>
          </form>
        </Panel>
      </div>
      <Panel title="当前能力边界">
        <div className="three-columns">
          <div className="guideline">
            <h3>付费 AI</h3>
            <Badge
              status={
                state.capabilities.ai?.enabled ? "available" : "unavailable"
              }
            />
            <p>
              {state.capabilities.ai?.reason ||
                "默认关闭。缺少明确预算与外发范围时不启用。"}
            </p>
          </div>
          <div className="guideline">
            <h3>定时运行</h3>
            <Badge
              status={
                state.capabilities.schedule?.enabled
                  ? "available"
                  : "unavailable"
              }
            />
            <p>
              {state.capabilities.schedule?.reason ||
                "默认关闭。尚未通过完整数据与自动化验收时，不提供直接启用开关。"}
            </p>
          </div>
          <div className="guideline">
            <h3>聚宽与第二台 Mac</h3>
            <Badge status="unverified" />
            <p>
              凭据和目标设备稍后提供。真实平台对账、macOS 13
              与跨机复现保留待验收。
            </p>
          </div>
        </div>
      </Panel>
    </>
  );
}
class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: false };
  }
  static getDerivedStateFromError() {
    return { error: true };
  }
  render() {
    return this.state.error ? (
      <div className="fatal">
        <h1>页面未能完成显示</h1>
        <p>
          当前记录格式与界面不兼容。请保留本地运行记录并重新载入；不会覆盖历史结果。
        </p>
        <button onClick={() => window.location.reload()}>重新载入</button>
      </div>
    ) : (
      this.props.children
    );
  }
}
createRoot(document.getElementById("root")).render(
  <ErrorBoundary>
    <GlossaryProvider>
      <App />
    </GlossaryProvider>
  </ErrorBoundary>,
);
