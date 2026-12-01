import { ResearchReportDownload } from "./ResearchReportDownload.jsx";
import { useResearchDraft } from "./useResearchDraft.js";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, downloadJSON } from "./api.js";
import { V04Schedule } from "./V04Schedule.jsx";
import { V04MacroRules } from "./V04MacroRules.jsx";
import {
  V04ReportViews,
  V04Conclusion,
  V04Correction,
  V04DailyViews,
} from "./V04Reports.jsx";
import { V04Reconciliation } from "./V04Reconciliation.jsx";
import { V04DataUpdates } from "./V04DataUpdates.jsx";
import { V04SavedRows } from "./V04SavedRows.jsx";
import { V04CorporateActions } from "./V04CorporateActions.jsx";
import "./V04Workbench.css";

const EMPTY = {
  datasets: [],
  strategies: [],
  runs: [],
  accounts: [],
  macro_sources: [],
};
const TABS = [
  ["strategies", "策略与因子"],
  ["research", "全市场研究"],
  ["macro", "独立宏观研究"],
  ["daily", "每日计划与账户"],
  ["reports", "研究报告"],
];
const TERMINAL = new Set([
  "succeeded",
  "completed",
  "failed",
  "blocked",
  "cancelled",
  "interrupted",
]);
const LABELS = {
  completed: "已完成",
  succeeded: "任务已完成",
  partial: "部分完成",
  blocked: "已阻断",
  failed: "失败",
  queued: "排队中",
  running: "运行中",
  cancelled: "已取消",
  interrupted: "已中断",
  synthetic: "合成测试资料",
  recorded: "当时保存的原件",
  reconstructed: "按历史发布资料重建",
  latest_series: "最新序列探索",
  waiting_macro: "等待宏观结论",
  macro_disallow: "宏观未放行",
  historical_replay: "历史回放账户",
  live: "今后逐日模拟账户",
  factor: "单因子研究",
  backtest: "策略回放",
  compare: "因子作用比较",
  macro: "独立宏观研究",
  effective: "已按时有效提交",
  late_computed_not_published: "已计算但过时，未发布指令",
  completed_hits: "扫描完整，有基础命中",
  completed_zero: "扫描完整，无基础命中",
  unknown: "资料不足，无法判断",
};
const pretty = (value) => JSON.stringify(value, null, 2);
const copy = (value) => JSON.parse(JSON.stringify(value));
const identity = (row) =>
  row?.account_id || row?.id || row?.version || row?.strategy_id || "";
const title = (row) =>
  row?.name || row?.definition?.name || row?.title || identity(row);
const label = (value) => LABELS[value] || value || "—";
const replaySectionLabel = (key) => {
  const names = {
    rows: "因子与标签",
    fills: "成交",
    equity_curve: "账户净值",
    metrics: "绩效统计",
    diagnostics: "因子诊断",
    results: "各比较对象",
    attribution: "变体归因",
    variant_count: "比较对象数量",
    strategy_version: "策略版本",
    daily_decisions: "逐日业务决定",
    python_execution_contract: "Python 固定运行约束",
    observations: "宏观原件",
    as_of_observations: "当时可用宏观版本",
    conclusion: "研究结论",
    supporting_evidence: "支持证据",
    opposing_evidence: "反证",
    limitations: "限制",
  };
  const match = key.match(/^variant_(\d+)\.(.+)$/);
  return match
    ? `${Number(match[1]) === 0 ? "基线" : `变体 ${match[1]}`}的${names[match[2]] || match[2]}`
    : names[key] || key;
};
const replayEqualityLabel = (value) =>
  value === true ? "相同" : value === false ? "存在差异" : "未核验";
const short = (value) =>
  value
    ? String(value).length > 22
      ? `${String(value).slice(0, 8)}…${String(value).slice(-8)}`
      : String(value)
    : "—";
const list = (value) => (Array.isArray(value) ? value : []);
const definitionOf = (row) =>
  row?.definition || row?.spec || row?.payload?.definition || row;
const factorDefault = {
  name: "20日动量",
  kind: "momentum",
  window: 20,
  price_basis: "raw",
};
const blankStudy = {
  question: "",
  hypothesis: "",
  control: "",
  seen_history: "",
  selection_process: "",
  conclusion_policy: "保留支持与反证，不按最高收益自动采用",
  start_date: "",
  end_date: "",
  scope: "declared_subset",
  groups: 5,
  label: { horizon: 5, as_of: "", definition: "next_open_adjusted_close" },
};
const blankObservation = {
  series: "",
  period: "",
  value: "",
  unit: "",
  published_at: "",
  acquired_at: "",
  source_url: "",
  source_text: "",
  evidence_kind: "reconstructed",
  revision: "original",
};
const blankMacroStudy = {
  question: "",
  hypothesis: "",
  control: "",
  seen_history: "",
  selection_process: "",
  conclusion_policy: "保留反证，不自动生成交易放行规则",
  as_of: "",
  supporting_evidence: [],
  opposing_evidence: [],
  limitations: [],
  conclusion: "",
  not_applicable: ["描述研究无交易标签、无交易成本和收益绩效"],
};

function parseJSON(text, name, array = false) {
  let result;
  try {
    result = JSON.parse(text);
  } catch {
    throw new Error(`${name}不是有效的 JSON，请检查引号、逗号和括号。`);
  }
  if (
    array
      ? !Array.isArray(result)
      : !result || typeof result !== "object" || Array.isArray(result)
  )
    throw new Error(`${name}须为${array ? "数组" : "对象"}。`);
  return result;
}
function saveBlob(filename, blob) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function downloadSaved(path) {
  const link = document.createElement("a");
  link.href = `/api/v1${path}`;
  link.download = "";
  link.click();
}
async function exportResponse(path) {
  const response = await fetch(`/api/v1${path}`, {
    credentials: "same-origin",
    cache: "no-store",
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(
      body.error?.message || `导出未完成（HTTP ${response.status}）。`,
    );
  }
  return response;
}
function Field({ label: caption, hint, wide, children }) {
  return (
    <label className={`field${wide ? " wide" : ""}`}>
      <span>{caption}</span>
      {React.isValidElement(children) && ["input", "textarea", "select"].includes(children.type)
        ? React.cloneElement(children, { "aria-label": children.props["aria-label"] || caption })
        : children}
      {hint && <small>{hint}</small>}
    </label>
  );
}
function Button({ children, primary, ...props }) {
  return (
    <button
      type="button"
      className={`button ${primary ? "primary" : "secondary"}`}
      {...props}
    >
      {children}
    </button>
  );
}
function Panel({ title: caption, aside, children }) {
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>{caption}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}
function JsonDetail({ title: caption = "查看完整记录", value }) {
  const [open, setOpen] = useState(false);
  return (
    <details
      className="v04-json"
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary>{caption}</summary>
      {open && <pre>{pretty(value)}</pre>}
    </details>
  );
}
function SelectRecords({
  caption,
  value,
  onChange,
  records,
  empty = "请先保存对应版本",
}) {
  return (
    <Field label={caption}>
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{empty}</option>
        {records.map((row) => (
          <option key={identity(row)} value={identity(row)}>
            {title(row)} · {short(identity(row))}
          </option>
        ))}
      </select>
    </Field>
  );
}
function RecordTable({ rows, columns, empty = "尚无记录。" }) {
  const [page, setPage] = useState(0);
  const pageSize = 30;
  useEffect(() => setPage(0), [rows]);
  if (!rows.length) return <p className="table-empty">{empty}</p>;
  const actualPage = Math.min(
    page,
    Math.max(0, Math.ceil(rows.length / pageSize) - 1),
  );
  return (
    <>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              {columns.map((column) => (
                <th key={column.key}>{column.title}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows
              .slice(actualPage * pageSize, (actualPage + 1) * pageSize)
              .map((row, i) => (
                <tr key={`${identity(row)}-${actualPage}-${i}`}>
                  {columns.map((column) => (
                    <td key={column.key}>
                      {column.render
                        ? column.render(row[column.key], row)
                        : typeof row[column.key] === "object"
                          ? pretty(row[column.key])
                          : String(row[column.key] ?? "—")}
                    </td>
                  ))}
                </tr>
              ))}
          </tbody>
        </table>
      </div>
      {rows.length > pageSize && (
        <div className="v04-pagination">
          <span>
            共 {rows.length} 条 · 第 {actualPage + 1} /{" "}
            {Math.ceil(rows.length / pageSize)} 页
          </span>
          <Button
            disabled={!actualPage}
            onClick={() => setPage(actualPage - 1)}
          >
            上一页
          </Button>
          <Button
            disabled={(actualPage + 1) * pageSize >= rows.length}
            onClick={() => setPage(actualPage + 1)}
          >
            下一页
          </Button>
        </div>
      )}
    </>
  );
}
function FileInput({ accept, onRead, onError, caption }) {
  return (
    <label className="v04-file">
      {caption}
      <input
        type="file"
        accept={accept}
        onChange={async (e) => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (!file) return;
          try {
            if (file.size > 64 * 1024 * 1024)
              throw new Error("文件超过64 MiB，请提供范围明确的输入。");
            await onRead(await file.text(), file.name);
          } catch (error) {
            onError(error.message);
          }
        }}
      />
    </label>
  );
}
function SourceEditor({ value, onChange, onError, mode = "strategy" }) {
  return (
    <>
      <Field
        label="Python 源码"
        hint={
          mode === "factor"
            ? "定义 evaluate(context, parameters, state)，逐证券返回 factors。因子每次接收空 state，返回状态不会跨日保存；历史计算使用本次提供的 history。"
            : "定义 evaluate(context, parameters, state)。只返回候选或指定批次退出；state 按新机会、旧仓管理阶段与策略版本分别延续。"
        }
        wide
      >
        <textarea
          className="code-editor"
          rows={17}
          spellCheck={false}
          value={value || ""}
          onChange={(e) => onChange(e.target.value)}
        />
      </Field>
      <p className="small muted">
        可用模块：bisect、collections（含
        collections.abc）、decimal、functools、heapq、itertools、math、operator、random、statistics。当前不支持
        pandas、NumPy、文件读写、联网或临时安装依赖。
      </p>
      <FileInput
        accept=".py,text/x-python,text/plain"
        caption="导入 .py 文件"
        onRead={(text) => {
          if (new TextEncoder().encode(text).length > 1_000_000)
            throw new Error("源码超过1,000,000字节。");
          onChange(text);
        }}
        onError={onError}
      />
    </>
  );
}

function FactorEditor({ value, onChange, onError, templates }) {
  const change = (key, next) => onChange({ ...value, [key]: next });
  return (
    <>
      <div className="form-grid">
        <Field label="因子名称">
          <input
            value={value.name || ""}
            onChange={(e) => change("name", e.target.value)}
          />
        </Field>
        <Field label="计算方式">
          <select
            value={value.kind}
            onChange={(e) => {
              const kind = e.target.value;
              onChange(
                kind === "python" && templates.python_factor
                  ? { ...copy(templates.python_factor), name: value.name }
                  : {
                      ...value,
                      kind,
                      ...(kind === "field" ? { field: "close" } : {}),
                    },
              );
            }}
          >
            <option value="momentum">区间涨幅</option>
            <option value="ma_gap">价格偏离均线</option>
            <option value="volatility">收益波动</option>
            <option value="field">单项数据字段</option>
            <option value="python">Python 自定义</option>
          </select>
        </Field>
        <Field label="历史窗口（交易日）">
          <input
            type="number"
            min="1"
            max="10000"
            value={value.window}
            onChange={(e) => change("window", Number(e.target.value))}
          />
        </Field>
        <Field label="价格口径">
          <select
            value={value.price_basis}
            onChange={(e) => change("price_basis", e.target.value)}
          >
            <option value="raw">原始价格</option>
            <option value="adjusted">按当时已知因子复权</option>
          </select>
        </Field>
        {value.kind === "field" && (
          <Field label="使用字段">
            <select
              value={value.field || "close"}
              onChange={(e) => change("field", e.target.value)}
            >
              {[
                ["open", "开盘"],
                ["high", "最高"],
                ["low", "最低"],
                ["close", "收盘"],
                ["volume", "成交量"],
                ["amount", "成交额"],
                ["circ_mv_yuan", "流通市值（元）"],
              ].map(([key, text]) => (
                <option key={key} value={key}>
                  {text}
                </option>
              ))}
            </select>
          </Field>
        )}
      </div>
      {value.kind === "python" && (
        <SourceEditor
          value={value.source}
          mode="factor"
          onChange={(text) => change("source", text)}
          onError={onError}
        />
      )}
    </>
  );
}

function DailyEvidence({ result }) {
  const evaluated = result.evaluation;
  const unknown = list(result.draft?.excluded).filter(
    (r) => r.status === "unknown",
  );
  return (
    <div className="v04-daily-evidence">
      <div className="v04-metrics">
        <div>
          <span>提交与发布时间状态</span>
          <strong>{label(result.publication?.status || result.status)}</strong>
          <small>提交有效不代表资料与扫描完整</small>
        </div>
        <div>
          <span>扫描与资料完整性</span>
          <strong>
            {evaluated ? label(evaluated.status) : "见执行或事件原件"}
          </strong>
        </div>
        <div>
          <span>新机会扫描</span>
          <strong>
            {evaluated?.scan_started === true
              ? "已扫描"
              : evaluated?.scan_started === false
                ? "按规则未扫描"
                : "不适用 / 未提供"}
          </strong>
        </div>
        <div>
          <span>执行约束未知</span>
          <strong>{result.draft ? unknown.length : "不适用 / 未提供"}</strong>
        </div>
      </div>
      {evaluated?.scan_started === false && (
        <p className="v04-note">
          没有启动新机会扫描是保存规则的明确结果；已有持仓的退出与管理单独核对。等待宏观资料和明确不放行会分别保留原因。
        </p>
      )}
      {unknown.length > 0 && (
        <RecordTable
          rows={unknown}
          columns={[
            { key: "security_id", title: "证券" },
            { key: "status", title: "状态", render: label },
            { key: "reason", title: "约束未知原因" },
          ]}
        />
      )}
      {list(evaluated?.missing).length > 0 && (
        <JsonDetail
          title="扫描中的完整资料缺失清单"
          value={evaluated.missing}
        />
      )}
      <JsonDetail
        title="宏观核验、旧仓退出与持仓管理依据"
        value={{
          macro: evaluated?.macro,
          exit_checks: evaluated?.exit_checks,
          position_management: evaluated?.position_management,
        }}
      />
    </div>
  );
}

const ACCOUNT_SECTIONS = [
  ["today", "按日运行"],
  ["account", "账户与版本"],
  ["events", "账户事件与纠错"],
  ["schedule", "定时与后台"],
];

function AccountSections({ active, onSelect, children }) {
  const prefix = React.useId();
  const tabId = key => prefix + "-tab-" + key;
  const panelId = key => prefix + "-panel-" + key;

  function handleKey(event) {
    const tabs = Array.from(event.currentTarget.querySelectorAll('[role="tab"]'));
    const index = tabs.indexOf(event.target);
    if (index < 0 || event.altKey || event.ctrlKey || event.metaKey) return;
    const count = tabs.length;
    let next;
    switch (event.key) {
      case "ArrowRight": next = (index + 1) % count; break;
      case "ArrowLeft": next = (index + count - 1) % count; break;
      case "Home": next = 0; break;
      case "End": next = count - 1; break;
      case "ArrowDown":
      case "ArrowUp": {
        const columns = getComputedStyle(event.currentTarget).gridTemplateColumns.split(" ").length;
        if (columns >= count) return;
        next = (index + count + (event.key === "ArrowDown" ? columns : -columns)) % count;
        break;
      }
      default: return;
    }
    event.preventDefault();
    tabs[next].focus();
    onSelect(ACCOUNT_SECTIONS[next][0]);
  }

  return (
    <div className="v04-account-sections">
      <div className="v04-account-tablist" role="tablist" aria-label="日常工作" onKeyDown={handleKey}>
        {ACCOUNT_SECTIONS.map(([key, name]) => (
          <button key={key} id={tabId(key)} type="button" role="tab" aria-selected={active === key}
            aria-controls={panelId(key)} tabIndex={active === key ? 0 : -1} onClick={() => onSelect(key)}>
            {name}
          </button>
        ))}
      </div>
      {ACCOUNT_SECTIONS.map(([key]) => (
        <div key={key} id={panelId(key)} className="v04-account-tabpanel" role="tabpanel"
          aria-labelledby={tabId(key)} tabIndex={0} hidden={active !== key}>
          {active === key && children}
        </div>
      ))}
    </div>
  );
}

export function V04Workbench({initialTab, accountId: routeAccount, reportId, draftId, section, onNavigate} = {}) {
  const [tab, setTab] = useState(initialTab || "strategies");
  const [dailySection, setDailySection] = useState(() =>
    ACCOUNT_SECTIONS.some(([key]) => key === section) ? section : (routeAccount ? "account" : "today"));
  const [newStrategyId, setNewStrategyId] = useState("");
  const [newAccountCash, setNewAccountCash] = useState("1000000");
  const [activationId, setActivationId] = useState("");
  const [planDataset, setPlanDataset] = useState("");
  const [openingDataset, setOpeningDataset] = useState("");
  const [activePlan, setActivePlan] = useState(null);
  const [effectiveError, setEffectiveError] = useState("");
  const macroInputActive = useRef(false);
  const macroDraft = useResearchDraft("macro-research", draftId);
  const [state, setState] = useState(EMPTY);
  const [templates, setTemplates] = useState({});
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [task, setTask] = useState(null);
  const [draft, setDraft] = useState(null);
  const [inputMode, setInputMode] = useState("visual");
  const [templateKey, setTemplateKey] = useState("momentum");
  const [definitionText, setDefinitionText] = useState("");
  const [factor, setFactor] = useState(factorDefault);
  const [factorUses, setFactorUses] = useState(["display"]);
  const [layerOptions, setLayerOptions] = useState({
    direction: "descending",
    operator: ">",
    threshold: "0",
    fraction: "1",
    intercept: "0.1",
    slope: "0.1",
    min: "0",
    max: "0.3",
    rebalance_existing: false,
  });
  const [datasetId, setDatasetId] = useState("");
  const [strategyId, setStrategyId] = useState("");
  const [datasetText, setDatasetText] = useState("");
  const [study, setStudy] = useState(blankStudy);
  const [studyText, setStudyText] = useState("");
  const [researchType, setResearchType] = useState("factor");
  const [variantIds, setVariantIds] = useState([]);
  const [initialCash, setInitialCash] = useState("1000000");
  const [observation, setObservation] = useState(blankObservation);
  const [observations, setObservations] = useState([]);
  const [observationText, setObservationText] = useState("");
  const [macroStudy, setMacroStudy] = useState(blankMacroStudy);
  const [macroStudyText, setMacroStudyText] = useState("");
  const [accountId, setAccountId] = useState(routeAccount || "");
  const [newAccountId, setNewAccountId] = useState("");
  const [accountMode, setAccountMode] = useState("historical_replay");
  const [corporatePolicy, setCorporatePolicy] = useState(
    "cn_individual_a_share",
  );
  const [account, setAccount] = useState(null);
  const accountRef = useRef(accountId);
  accountRef.current = accountId;
  const [signalDate, setSignalDate] = useState(() => initialTab === "daily" ? new URLSearchParams(location.search).get("date") || "" : "");
  const [executionDate, setExecutionDate] = useState(() => initialTab === "daily" ? new URLSearchParams(location.search).get("execution") || "" : "");
  const [macroMode, setMacroMode] = useState("independent");
  const [macroSourceId, setMacroSourceId] = useState("");
  const [studySource, setStudySource] = useState("");
  const [macroRule, setMacroRule] = useState("");
  const [dailyResult, setDailyResult] = useState(null);
  const [report, setReport] = useState(null);
  const [reportSearch, setReportSearch] = useState("");
  const [reportType, setReportType] = useState("");
  const [sampleResult, setSampleResult] = useState(null);
  const [exportTable, setExportTable] = useState("rows");
  const [exportStatus, setExportStatus] = useState("");
  const [exportSecurity, setExportSecurity] = useState("");
  const [activationAction, setActivationAction] = useState("activate");
  const [effectiveDate, setEffectiveDate] = useState("");
  const [activationReason, setActivationReason] = useState("");
  const [activationResult, setActivationResult] = useState(null);
  const [eventText, setEventText] = useState("");
  const [eventKey, setEventKey] = useState("");
  const [correctionText, setCorrectionText] = useState("");
  const [draftReason, setDraftReason] = useState("");

  const refresh = useCallback(async () => {
    const next = await api("/v04/state");
    setState({ ...EMPTY, ...next });
    return next;
  }, []);
  const initialize = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [next, available] = await Promise.all([
        api("/v04/state"),
        api("/v04/templates"),
      ]);
      setState({ ...EMPTY, ...next });
      setTask(
        (old) =>
          old ||
          list(next.tasks).find((item) => !TERMINAL.has(item.status)) ||
          null,
      );
      setTemplates(available);
      setDraft((old) => old || copy(available.momentum));
      if (available.study_template)
        setStudy((old) =>
          old.question ? old : copy(available.study_template),
        );
      if (available.macro_template && !initialTab && !draftId)
        setMacroStudy((old) =>
          old.question
            ? old
            : copy(available.macro_template.study || available.macro_template),
        );
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    initialize();
  }, [initialize]);
  useEffect(() => {
    setSampleResult(null);
  }, [strategyId, datasetId, study.start_date]);
  useEffect(() => {
    if (!initialTab && !datasetId && state.datasets.length === 1) setDatasetId(identity(state.datasets[0]));
  }, [state.datasets, datasetId, initialTab]);
  useEffect(() => {
    let live = true;
    if(reportId) api("/v04/runs/" + encodeURIComponent(reportId)).then(row => {if(live)setReport(row);}).catch(e => {if(live)setError(e.message);});
    return () => { live = false; };
  }, [reportId]);
  useEffect(() => {
    let live = true;
    if(accountId) api("/v04/accounts/" + encodeURIComponent(accountId)).then(row => {if(live)setAccount(row);}).catch(e => {if(live)setError(e.message);});
    return () => {live=false;};
  }, [accountId]);
  useEffect(() => {
    let live = true;
    setActivePlan(null);setEffectiveError("");
    if(accountId && signalDate) api("/v04/accounts/"+encodeURIComponent(accountId)+"/effective-version?date="+encodeURIComponent(signalDate))
      .then(row=>{if(live)setActivePlan(row);}).catch(e=>{if(live)setEffectiveError(e.message);});
    return ()=>{live=false;};
  }, [accountId,signalDate,activationResult]);
  useEffect(() => {
    let live=true;
    if(tab==="macro" && draftId) api("/research-assets/drafts/"+encodeURIComponent(draftId)).then(row=>{
      if(!live)return;
      if(row.asset_type!=="macro-research")throw new Error("这份草稿不属于宏观原件研究。");
      const e=row.editor;setObservation(e.observation || blankObservation);setObservations(e.observations || []);
      setObservationText(e.observationText || "");setMacroStudy(e.macroStudy || blankMacroStudy);setMacroStudyText(e.macroStudyText || "");
      macroDraft.attach(row);
    }).catch(e=>{if(live)setError(e.message);});
    return ()=>{live=false;};
  }, [draftId]);
  useEffect(() => {
    if (!macroInputActive.current || tab!=="macro") return;
    macroDraft.stage({observation,observations,observationText,macroStudy,macroStudyText}, macroStudy.question || observation.series || "宏观研究草稿");
    macroInputActive.current = false;
  }, [observation,observations,observationText,macroStudy,macroStudyText]);
  useEffect(() => {
    if (!task?.id || TERMINAL.has(task.status)) return;
    let alive = true;
    let timer;
    const poll = async () => {
      try {
        const next = await api(`/tasks/${encodeURIComponent(task.id)}`);
        if (!alive) return;
        if (TERMINAL.has(next.status)) {
          await refresh();
          if (next.payload?.account_id && next.kind !== "v04_research") {
            const current = await api(
              `/v04/accounts/${encodeURIComponent(next.payload.account_id)}`,
            );
            const savedDaily = list(current.daily).find(
              (row) => row.id === next.result?.id,
            );
            const detail = savedDaily
              ? await api(`/v04/daily/${encodeURIComponent(savedDaily.id)}`)
              : list(current.openings).find(
                  (row) => row.id === next.result?.id,
                ) ||
                next.result || { status: next.status, error: next.error };
            if (alive && next.payload.account_id === accountRef.current) {
              setAccount(current);
              setDailyResult(detail);
            }
          }
          if (alive) {
            setNotice(
              `${label(next.status)}。研究结果、每日提交或执行状态以保存记录为准。`,
            );
            setTask(next);
          }
        } else {
          setTask(next);
          timer = setTimeout(poll, 1500);
        }
      } catch (e) {
        if (alive) {
          setError(e.message);
          timer = setTimeout(poll, 4000);
        }
      }
    };
    timer = setTimeout(poll, 500);
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [task?.id, task?.status, refresh]);
  const act = async (operation, success) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await operation();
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
  const startResearch = (payload) =>
    act(async () => {
      const result = await api("/v04/research", payload);
      const id = result.task_id || result.task?.id || result.id;
      if (id)
        setTask(
          result.task ||
            (result.status && result.id ? result : { id, status: "queued" }),
        );
      return result;
    }, "研究已提交。任务完成与研究覆盖是否完整会分别显示。");
  const watchTask = (result) => {
    const id = result.task_id || result.task?.id || result.id;
    if (id)
      setTask(
        result.task ||
          (result.status && result.id ? result : { id, status: "queued" }),
      );
    return result;
  };
  const editDraft = (section, key, value) =>
    setDraft((old) =>
      section
        ? { ...old, [section]: { ...old[section], [key]: value } }
        : { ...old, [key]: value },
    );
  const loadDraft = (value) => {
    if (!value) return;
    const next = copy(value);
    delete next.version;
    setDraft(next);
    setDefinitionText(pretty(next));
    setInputMode(next.kind === "python" ? "python" : "visual");
    setNotice("已载入草稿。保存后生成新版本；账户不会自动切换。");
  };
  const changeInputMode = (mode) => {
    try {
      let next = draft;
      if (inputMode === "agent") next = parseJSON(definitionText, "策略定义");
      if (
        mode !== "agent" &&
        (!next ||
          ["entry", "portfolio", "exit", "execution", "universe"].some(
            (key) =>
              !next[key] ||
              typeof next[key] !== "object" ||
              Array.isArray(next[key]),
          ) ||
          !Array.isArray(next.factor_layers) ||
          next.factor_layers.some(
            (layer) => !layer || !Array.isArray(layer.uses),
          ))
      ) {
        throw new Error(
          "请先补齐完整策略模板中的入场、退出、仓位、执行、范围和因子作用定义。",
        );
      }
      if (mode === "python" && next?.kind !== "python") {
        if (!templates.python_strategy)
          throw new Error("尚未取得 Python 策略模板。");
        next = {
          ...copy(templates.python_strategy),
          name: next?.name || templates.python_strategy.name,
        };
      }
      if (mode === "agent") setDefinitionText(pretty(next));
      setDraft(next);
      setInputMode(mode);
      setError("");
    } catch (e) {
      setError(e.message);
    }
  };
  const addFactorLayer = () => {
    if (!draft) return;
    const rule = {
      operator: layerOptions.operator,
      threshold: layerOptions.threshold,
    };
    const layer = { factor: copy(factor), uses: [...factorUses] };
    if (!layer.uses.length) {
      setError("请选择至少一个因子用途。");
      return;
    }
    if (factorUses.includes("rank")) layer.direction = layerOptions.direction;
    if (factorUses.includes("filter")) layer.filter = rule;
    if (factorUses.includes("exit"))
      layer.exit = { ...rule, fraction: layerOptions.fraction };
    if (factorUses.includes("position"))
      layer.position = {
        intercept: layerOptions.intercept,
        slope: layerOptions.slope,
        min: layerOptions.min,
        max: layerOptions.max,
        rebalance_existing: layerOptions.rebalance_existing,
      };
    const next = {
      ...draft,
      factor_layers: [...list(draft.factor_layers), layer],
    };
    setDraft(next);
    setDefinitionText(pretty(next));
    setNotice("因子已加入当前草稿；保存版本后生效。退出用途仍受批次归属约束。");
  };
  const saveStrategy = () =>
    act(async () => {
      const definition =
        inputMode === "agent" ? parseJSON(definitionText, "策略定义") : draft;
      if (!definition) throw new Error("请先载入策略模板。");
      const result = await api("/v04/strategies", { definition });
      setStrategyId(identity(result));
      return result;
    }, "策略版本已保存。它可以用于研究；采用到账户须在账户页单独操作。");
  const filteredReports = useMemo(
    () =>
      list(state.runs).filter(
        (row) =>
          (!reportType ||
            (row.type || row.run_kind || row.research_type) === reportType) &&
          pretty(row).toLowerCase().includes(reportSearch.toLowerCase()),
      ),
    [state.runs, reportType, reportSearch],
  );
  const viewReport = (row) =>
    act(async () => {
      const value = await api(`/v04/runs/${encodeURIComponent(identity(row))}`);
      if (initialTab && onNavigate) onNavigate("v04", {tab:"reports",id:identity(row)});
      else { setReport(value); setTab("reports"); }
      return value;
    });
  const inspectAccount = (id = accountId) =>
    act(async () => {
      if (!id) throw new Error("请选择账户。");
      const value = await api(`/v04/accounts/${encodeURIComponent(id)}`);
      setAccount(value);
      return value;
    });
  const rememberAccount = patch => {
    if (initialTab !== "daily") return;
    const url = new URL(window.location.href);
    for (const [key,value] of Object.entries(patch)) {
      if (value) url.searchParams.set(key,value);
      else url.searchParams.delete(key);
    }
    history.replaceState(history.state,"",url);
  };
  const chooseSection = section => {
    setDailySection(section);
    rememberAccount({section});
  };
  const selectAccount = (id) => {
    setAccountId(id);
    rememberAccount({id,section:dailySection});
    setPlanDataset(""); setOpeningDataset(""); setActivePlan(null);
    setAccount(null);
    setDailyResult(null);
    setActivationId(""); setActivationResult(null);
  };
  const submitStudy = () => {
    let registered;
    try {
      registered = study;
      if (!datasetId) throw new Error("请选择数据版本。");
      if (researchType !== "factor" && !strategyId)
        throw new Error("请选择基线策略版本。");
    } catch (e) {
      setError(e.message);
      return;
    }
    startResearch({
      type: researchType,
      dataset_id: datasetId,
      strategy_id: researchType === "factor" ? null : strategyId,
      factor,
      study: registered,
      initial_cash: initialCash,
      ...(researchType === "compare"
        ? { variant_strategy_ids: variantIds.filter((id) => id !== strategyId) }
        : {}),
    });
  };
  const outcome = report?.result || report?.output || report;
  const reportEvidence =
    outcome?.evidence_kind ||
    outcome?.evidence ||
    state.datasets.find((row) => identity(row) === report?.dataset_id)
      ?.evidence_kind ||
    [
      ...new Set(
        list(outcome?.observations)
          .map((row) => row.evidence_kind)
          .filter(Boolean),
      ),
    ]
      .map(label)
      .join("、");
  const taskPercent =
    typeof task?.progress === "number"
      ? Math.round(Math.min(1, Math.max(0, task.progress)) * 100)
      : null;

  return (
    <div className="v04-workbench" onChangeCapture={()=>{if(tab==="macro")macroInputActive.current=true;}}>

      <div className="page-heading">
        <div>
          <h1>{initialTab ? ({strategies:"完整策略定义",research:section==="data"?"研究资料与覆盖":"按登记资料开展研究",macro:"宏观原件与研究判断",daily:"每日计划与模拟账户",reports:report?.request?.study?.question||"研究报告"})[tab] : "从证据到每日计划"}</h1>
          <p>
            {({macro:"保存原始发布与修订，记录支持证据、反证与适用范围。",daily:"查看选定账户的每日发布、模拟执行和持仓归属。",reports:"按本次实际使用的资料和版本复核。",research:"用已登记的资料逐日验证问题，保留缺失和失败记录。",strategies:"可从现有模板、Python 或结构化定义保存一个版本。"})[tab]}
          </p>
        </div>
        <Button disabled={busy || loading} onClick={initialize}>
          刷新版本与结果
        </Button>
      </div>
      {!initialTab && <><div className="v04-summary">
        <span>
          <b>{state.datasets.length}</b> 数据版本
        </span>
        <span>
          <b>{state.strategies.length}</b> 策略版本
        </span>
        <span>
          <b>{state.runs.length}</b> 研究记录
        </span>
        <span>
          <b>{state.accounts.length}</b> 模拟账户
        </span>
      </div>
      <nav className="tabs v04-tabs" aria-label="新版研究工作台">
        {TABS.map(([key, text]) => (
          <button
            key={key}
            type="button"
            aria-current={tab === key ? "page" : undefined}
            className={tab === key ? "selected" : ""}
            onClick={() => setTab(key)}
          >
            {text}
          </button>
        ))}
      </nav></>}
      {error && (
        <div role="alert" className="message error">
          <div>
            <b>本次操作未完成</b>
            <p>{error}</p>
          </div>
          <button
            className="icon-button"
            aria-label="关闭错误提示"
            onClick={() => setError("")}
          >
            ×
          </button>
        </div>
      )}
      {notice && (
        <div role="status" className="message success">
          <p>{notice}</p>
        </div>
      )}
      {tab==="macro" && macroDraft.message && <p role="status">{macroDraft.message}</p>}
      {task && (
        <div className="v04-task" role="status">
          <div>
            <b>{label(task.status)}</b>
            <span>
              {task.message || "任务结果和阻断原因将保留在对应记录中。"}
            </span>
          </div>
          <code>{short(task.id)}</code>
          {task.kind==="v04_research" && task.result?.id && <Button onClick={()=>viewReport({id:task.result.id})}>打开已保存的研究报告</Button>}
          {taskPercent !== null && (
            <progress max="100" value={taskPercent} aria-label="任务进度" />
          )}
          {task.error && <p>{task.error.message || pretty(task.error)}</p>}
        </div>
      )}
      {loading ? (
        <div className="loading">
          <span className="spinner" />
          正在读取新版合同与保存记录…
        </div>
      ) : (
        <>
          {tab === "strategies" && (
            <>
              <div className="v04-note">
                模板用于核对流程与规则，不表示策略已经验证。可视化、Agent JSON
                和 Python 都保存到同一策略版本库。
              </div>
              <div className="v04-columns">
                <Panel title="定义完整策略">
                  <div className="v04-template">
                    <Field label="起始模板">
                      <select
                        value={templateKey}
                        onChange={(e) => setTemplateKey(e.target.value)}
                      >
                        <option value="momentum">非 BBI：动量测试</option>
                        <option value="bbi">BBI-MA60：严格 B 适配测试</option>
                        <option value="python_strategy">Python 测试策略</option>
                      </select>
                    </Field>
                    <Button
                      disabled={busy || !templates[templateKey]}
                      onClick={() => loadDraft(templates[templateKey])}
                    >
                      载入为新草稿
                    </Button>
                  </div>
                  <div className="tabs" aria-label="定义输入方式">
                    {[
                      ["visual", "可视化参数"],
                      ["agent", "Agent JSON"],
                      ["python", "Python 代码"],
                    ].map(([key, text]) => (
                      <button
                        type="button"
                        key={key}
                        className={inputMode === key ? "selected" : ""}
                        onClick={() => changeInputMode(key)}
                      >
                        {text}
                      </button>
                    ))}
                  </div>
                  {draft && inputMode !== "agent" && (
                    <>
                      <div className="form-grid">
                        <Field label="策略名称">
                          <input
                            value={draft.name || ""}
                            onChange={(e) =>
                              editDraft(null, "name", e.target.value)
                            }
                          />
                        </Field>
                        <Field
                          label="规则家族"
                          hint="同一思路的不同版本共用家族；历史版本独立保留。"
                        >
                          <input
                            value={draft.family_id || ""}
                            onChange={(e) =>
                              editDraft(null, "family_id", e.target.value)
                            }
                          />
                        </Field>
                        <Field label="历史窗口">
                          <input
                            type="number"
                            min="2"
                            max="10000"
                            value={draft.entry?.window || ""}
                            disabled={draft.kind === "bbi_pullback"}
                            onChange={(e) =>
                              editDraft(
                                "entry",
                                "window",
                                Number(e.target.value),
                              )
                            }
                          />
                        </Field>
                        <Field label="价格口径">
                          <select
                            value={draft.price_basis}
                            disabled={draft.kind === "bbi_pullback"}
                            onChange={(e) =>
                              editDraft(null, "price_basis", e.target.value)
                            }
                          >
                            <option value="raw">原始价格</option>
                            <option value="adjusted">按当时资料动态复权</option>
                          </select>
                        </Field>
                        {draft.kind !== "python" && (
                          <Field
                            label={
                              draft.kind === "bbi_pullback"
                                ? "J 值低于"
                                : "入场指标高于"
                            }
                          >
                            <input
                              value={
                                draft.kind === "bbi_pullback"
                                  ? draft.entry?.j_threshold
                                  : draft.entry?.threshold
                              }
                              onChange={(e) =>
                                editDraft(
                                  "entry",
                                  draft.kind === "bbi_pullback"
                                    ? "j_threshold"
                                    : "threshold",
                                  e.target.value,
                                )
                              }
                            />
                          </Field>
                        )}
                        <Field
                          label="每只股票目标比例"
                          hint="0.1 表示10%。最终股数由统一执行模块发布前确定。"
                        >
                          <input
                            value={draft.portfolio?.target_weight || ""}
                            onChange={(e) =>
                              editDraft(
                                "portfolio",
                                "target_weight",
                                e.target.value,
                              )
                            }
                          />
                        </Field>
                        <Field label="单只股票比例上限">
                          <input
                            value={draft.portfolio?.max_single_weight || ""}
                            onChange={(e) =>
                              editDraft(
                                "portfolio",
                                "max_single_weight",
                                e.target.value,
                              )
                            }
                          />
                        </Field>
                        <Field label="最多持有股票数">
                          <input
                            type="number"
                            min="1"
                            value={draft.portfolio?.max_positions || ""}
                            onChange={(e) =>
                              editDraft(
                                "portfolio",
                                "max_positions",
                                Number(e.target.value),
                              )
                            }
                          />
                        </Field>
                        <Field label="当批最多买入不同股票数">
                          <input
                            type="number"
                            min="1"
                            value={draft.portfolio?.max_buy_securities || ""}
                            onChange={(e) =>
                              editDraft(
                                "portfolio",
                                "max_buy_securities",
                                Number(e.target.value),
                              )
                            }
                          />
                        </Field>
                        <Field label="发布前现金不足时">
                          <select
                            value={draft.execution?.cash_policy || ""}
                            onChange={(e) =>
                              editDraft(
                                "execution",
                                "cash_policy",
                                e.target.value,
                              )
                            }
                          >
                            <option value="shrink_before_publish">
                              按合法交易单位缩量后发布
                            </option>
                            <option value="skip">整单跳过</option>
                          </select>
                        </Field>
                        <Field label="持仓期限（交易日，留空表示不用）">
                          <input
                            type="number"
                            min="1"
                            value={draft.exit?.max_hold_days ?? ""}
                            onChange={(e) =>
                              editDraft(
                                "exit",
                                "max_hold_days",
                                e.target.value === ""
                                  ? null
                                  : Number(e.target.value),
                              )
                            }
                          />
                        </Field>
                        <Field label="允许对已有股票加仓">
                          <select
                            value={String(
                              Boolean(draft.portfolio?.add_to_existing),
                            )}
                            onChange={(e) =>
                              editDraft(
                                "portfolio",
                                "add_to_existing",
                                e.target.value === "true",
                              )
                            }
                          >
                            <option value="false">不允许</option>
                            <option value="true">
                              允许，仍检查同股和账户上限
                            </option>
                          </select>
                        </Field>
                      </div>
                      {inputMode === "python" && (
                        <>
                          <SourceEditor
                            value={draft.source}
                            onChange={(text) => editDraft(null, "source", text)}
                            onError={setError}
                          />
                          <div className="v04-note">
                            新机会和旧持仓分两次调用：new_opportunities
                            返回候选，position_management
                            只返回传入批次的退出。模板中的时间退出等公共规则仍会执行；Python
                            返回空退出不会取消这些规则。请核对下方完整定义。操作系统保护须实际通过后才运行；这不是任意恶意代码安全保证。
                          </div>
                        </>
                      )}
                      <JsonDetail
                        title="核对所有入场、退出、费用和状态规则"
                        value={draft}
                      />
                    </>
                  )}
                  {inputMode === "agent" && (
                    <>
                      <p className="small muted">
                        把完整模板交给
                        Agent，要求明确范围、入场、退出、仓位、费用、缺值及批次规则。返回完整
                        JSON 后粘贴在此；后台与其他入口使用同一校验。
                      </p>
                      <Field label="完整策略定义">
                        <textarea
                          className="code-editor"
                          rows={24}
                          value={definitionText}
                          onChange={(e) => setDefinitionText(e.target.value)}
                          spellCheck={false}
                        />
                      </Field>
                      <FileInput
                        caption="导入策略 JSON"
                        accept=".json,application/json"
                        onRead={(text) => {
                          parseJSON(text, "策略定义");
                          setDefinitionText(text);
                        }}
                        onError={setError}
                      />
                    </>
                  )}
                  <details className="v04-json">
                    <summary>暂存尚未补全的草稿</summary>
                    <Field label="尚缺内容与暂存原因">
                      <textarea
                        rows={3}
                        value={draftReason}
                        onChange={(e) => setDraftReason(e.target.value)}
                      />
                    </Field>
                    <Button
                      disabled={busy || !draftReason.trim()}
                      onClick={() =>
                        act(() => {
                          const definition =
                            inputMode === "agent"
                              ? parseJSON(definitionText, "策略草稿")
                              : draft;
                          if (!definition) throw new Error("请先填写草稿。");
                          return api("/v04/strategies/drafts", {
                            definition,
                            reason: draftReason,
                          });
                        }, "草稿已保存。它不是可执行版本，不能用于研究或绑定账户。")
                      }
                    >
                      只保存未完成草稿
                    </Button>
                  </details>
                  <div className="form-footer">
                    <span className="small muted">
                      保存不自动采用，不改写历史版本。
                    </span>
                    <Button
                      primary
                      disabled={busy || !draft}
                      onClick={saveStrategy}
                    >
                      保存并校验新版本
                    </Button>
                  </div>
                </Panel>
                <Panel title="已保存版本">
                  <RecordTable
                    rows={list(state.strategies)}
                    columns={[
                      {
                        key: "name",
                        title: "策略",
                        render: (_, row) => (
                          <button
                            type="button"
                            className="table-link"
                            onClick={() => loadDraft(definitionOf(row))}
                          >
                            {title(row)}
                          </button>
                        ),
                      },
                      {
                        key: "id",
                        title: "版本",
                        render: (_, row) => <code>{short(identity(row))}</code>,
                      },
                      {
                        key: "kind",
                        title: "类型",
                        render: (_, row) => definitionOf(row)?.kind || "策略",
                      },
                    ]}
                    empty="先载入模板并保存一个版本。"
                  />
                  <p className="small muted">
                    点击名称复制为草稿。账户采用版本在“每日计划与账户”中明确选择。
                  </p>
                  <h3>未完成草稿（不可启用）</h3>
                  <RecordTable
                    rows={list(state.strategy_drafts)}
                    columns={[
                      {
                        key: "definition",
                        title: "草稿",
                        render: (_, row) => (
                          <button
                            className="table-link"
                            onClick={() => {
                              setDraft(copy(row.definition));
                              setDefinitionText(pretty(row.definition));
                              setInputMode("agent");
                              setDraftReason(row.reason || "");
                              setNotice(
                                "未完成草稿已载入JSON编辑。补全并通过完整校验前不能执行。",
                              );
                            }}
                          >
                            {row.definition?.name || short(row.id)}
                          </button>
                        ),
                      },
                      { key: "reason", title: "待补内容" },
                      { key: "created_at", title: "保存时间" },
                    ]}
                  />
                </Panel>
              </div>
              <Panel title="独立定义因子，再选择它怎样影响策略">
                <FactorEditor
                  value={factor}
                  onChange={setFactor}
                  onError={setError}
                  templates={templates}
                />
                <div className="v04-checks">
                  {[
                    ["display", "只展示"],
                    ["rank", "参与排序"],
                    ["filter", "筛选候选"],
                    ["position", "调整目标仓位"],
                    ["exit", "触发批次退出"],
                  ].map(([key, text]) => (
                    <label key={key}>
                      <input
                        type="checkbox"
                        checked={factorUses.includes(key)}
                        onChange={(e) =>
                          setFactorUses(
                            e.target.checked
                              ? [...factorUses, key]
                              : factorUses.filter((item) => item !== key),
                          )
                        }
                      />
                      {text}
                    </label>
                  ))}
                </div>
                <div className="form-grid">
                  {factorUses.includes("rank") && (
                    <Field label="排序方向">
                      <select
                        value={layerOptions.direction}
                        onChange={(e) =>
                          setLayerOptions({
                            ...layerOptions,
                            direction: e.target.value,
                          })
                        }
                      >
                        <option value="descending">数值越大越优先</option>
                        <option value="ascending">数值越小越优先</option>
                      </select>
                    </Field>
                  )}
                  {(factorUses.includes("filter") ||
                    factorUses.includes("exit")) && (
                    <>
                      <Field label="触发比较">
                        <select
                          value={layerOptions.operator}
                          onChange={(e) =>
                            setLayerOptions({
                              ...layerOptions,
                              operator: e.target.value,
                            })
                          }
                        >
                          {[">", ">=", "<", "<=", "=="].map((op) => (
                            <option key={op}>{op}</option>
                          ))}
                        </select>
                      </Field>
                      <Field label="阈值">
                        <input
                          value={layerOptions.threshold}
                          onChange={(e) =>
                            setLayerOptions({
                              ...layerOptions,
                              threshold: e.target.value,
                            })
                          }
                        />
                      </Field>
                    </>
                  )}
                  {factorUses.includes("exit") && (
                    <Field label="该批次退出比例">
                      <input
                        value={layerOptions.fraction}
                        onChange={(e) =>
                          setLayerOptions({
                            ...layerOptions,
                            fraction: e.target.value,
                          })
                        }
                      />
                    </Field>
                  )}
                  {factorUses.includes("position") && (
                    <>
                      {[
                        ["intercept", "基础仓位"],
                        ["slope", "每单位因子增加的仓位"],
                        ["min", "最低仓位"],
                        ["max", "最高仓位"],
                      ].map(([key, text]) => (
                        <Field key={key} label={text}>
                          <input
                            value={layerOptions[key]}
                            onChange={(e) =>
                              setLayerOptions({
                                ...layerOptions,
                                [key]: e.target.value,
                              })
                            }
                          />
                        </Field>
                      ))}
                      <Field label="是否调整已有仓位">
                        <select
                          value={String(layerOptions.rebalance_existing)}
                          onChange={(e) =>
                            setLayerOptions({
                              ...layerOptions,
                              rebalance_existing: e.target.value === "true",
                            })
                          }
                        >
                          <option value="false">只影响新买入</option>
                          <option value="true">允许按明确批次提出减仓</option>
                        </select>
                      </Field>
                    </>
                  )}
                </div>
                <div className="actions">
                  <Button
                    disabled={busy || !draft || inputMode === "agent"}
                    onClick={addFactorLayer}
                  >
                    加入当前策略草稿
                  </Button>
                  <Button
                    onClick={() => {
                      setTab("research");
                      setResearchType("factor");
                    }}
                  >
                    直接研究这个因子
                  </Button>
                  <Button
                    onClick={() =>
                      downloadJSON("factor-definition.json", factor)
                    }
                  >
                    导出因子定义
                  </Button>
                </div>
                <p className="small muted">
                  完整股票范围的单因子研究不会预先运行
                  BBI。未知值会保留原因，不作为零参与筛选。
                </p>
                {list(draft?.factor_layers).map((layer, i) => (
                  <div className="v04-layer" key={i}>
                    <span>
                      {layer.factor?.name || layer.factor?.kind} ·{" "}
                      {layer.uses.join(" / ")}
                    </span>
                    <Button
                      disabled={inputMode === "agent"}
                      onClick={() =>
                        setDraft({
                          ...draft,
                          factor_layers: draft.factor_layers.filter(
                            (_, index) => index !== i,
                          ),
                        })
                      }
                    >
                      从草稿移除
                    </Button>
                    <JsonDetail title="核对本层定义" value={layer} />
                  </div>
                ))}
              </Panel>
            </>
          )}
          {tab === "research" && (
            <>
              <div className="v04-note">
                先登记问题与已看过的历史，再运行。完整应纳范围、有效样本和缺失原因分开报告；分组标签收益不等于可交易账户净收益。
              </div>
              {section!=="data" && <Panel title="选择资料与研究问题">
                <div className="form-grid">
                  <Field label="研究类型">
                    <select
                      value={researchType}
                      onChange={(e) => setResearchType(e.target.value)}
                    >
                      <option value="factor">独立单因子研究</option>
                      <option value="backtest">完整策略历史回放</option>
                      <option value="compare">比较因子作用版本</option>
                    </select>
                  </Field>
                  <SelectRecords
                    caption="已保存数据版本"
                    value={datasetId}
                    onChange={setDatasetId}
                    records={list(state.datasets)}
                  />
                  {researchType !== "factor" && (
                    <SelectRecords
                      caption="基线策略版本"
                      value={strategyId}
                      onChange={setStrategyId}
                      records={list(state.strategies)}
                    />
                  )}
                  <Field label="初始现金（策略回放使用）">
                    <input
                      value={initialCash}
                      onChange={(e) => setInitialCash(e.target.value)}
                    />
                  </Field>
                  <Field label="研究开始日">
                    <input
                      type="date"
                      value={study.start_date || ""}
                      onChange={(e) =>
                        setStudy({ ...study, start_date: e.target.value })
                      }
                    />
                  </Field>
                  <Field label="研究结束日">
                    <input
                      type="date"
                      value={study.end_date || ""}
                      onChange={(e) =>
                        setStudy({ ...study, end_date: e.target.value })
                      }
                    />
                  </Field>
                  <Field
                    label="登记的股票范围"
                    hint="完整沪深范围须有历史成员证据；界面选择不能替代证明。"
                  >
                    <select
                      value={study.scope || "declared_subset"}
                      onChange={(e) =>
                        setStudy({ ...study, scope: e.target.value })
                      }
                    >
                      <option value="declared_subset">
                        明确选择的局部范围
                      </option>
                      <option value="declared_full_shsz">
                        完整沪深应纳范围
                      </option>
                    </select>
                  </Field>
                  <Field label="标签观察截止日">
                    <input
                      type="date"
                      value={study.label?.as_of || ""}
                      onChange={(e) =>
                        setStudy({
                          ...study,
                          label: { ...study.label, as_of: e.target.value },
                        })
                      }
                    />
                  </Field>
                  <Field label="标签期限（交易日）">
                    <input
                      type="number"
                      min="1"
                      max="252"
                      value={study.label?.horizon || 5}
                      onChange={(e) =>
                        setStudy({
                          ...study,
                          label: {
                            ...study.label,
                            horizon: Number(e.target.value),
                          },
                        })
                      }
                    />
                  </Field>
                  <Field label="标签口径">
                    <select
                      value={
                        study.label?.definition || "next_open_adjusted_close"
                      }
                      onChange={(e) =>
                        setStudy({
                          ...study,
                          label: { ...study.label, definition: e.target.value },
                        })
                      }
                    >
                      <option value="next_open_adjusted_close">
                        次日开盘至期限末收盘，按复权依据计算
                      </option>
                      <option value="next_open_raw_close">
                        次日开盘至期限末收盘，使用原价
                      </option>
                    </select>
                  </Field>
                  {[
                    ["question", "这次要回答什么问题"],
                    ["hypothesis", "什么结果会支持或否定假设"],
                    ["control", "与什么基线比较"],
                    ["seen_history", "哪些历史已经看过"],
                    ["selection_process", "本次范围与参数怎样选出"],
                    ["conclusion_policy", "怎样形成结论并保留反例"],
                  ].map(([key, text]) => (
                    <Field key={key} label={text}>
                      <textarea
                        rows={2}
                        value={
                          typeof study[key] === "string"
                            ? study[key]
                            : pretty(study[key] ?? "")
                        }
                        onChange={(e) =>
                          setStudy({ ...study, [key]: e.target.value })
                        }
                      />
                    </Field>
                  ))}
                </div>
                {researchType === "factor" && (
                  <div className="v04-inset">
                    <h3>本次独立因子</h3>
                    <FactorEditor
                      value={factor}
                      onChange={setFactor}
                      onError={setError}
                      templates={templates}
                    />
                  </div>
                )}
                {researchType === "compare" && (
                  <div className="v04-inset">
                    <h3>候选作用版本</h3>
                    <p className="small muted">
                      请先分别保存仅展示、排序、筛选、仓位或退出版本，再选择同资料比较；不会自动采用收益最高者。
                    </p>
                    <div className="v04-checks">
                      {list(state.strategies)
                        .filter((row) => identity(row) !== strategyId)
                        .map((row) => (
                          <label key={identity(row)}>
                            <input
                              type="checkbox"
                              checked={variantIds.includes(identity(row))}
                              onChange={(e) =>
                                setVariantIds(
                                  e.target.checked
                                    ? [...variantIds, identity(row)]
                                    : variantIds.filter(
                                        (id) => id !== identity(row),
                                      ),
                                )
                              }
                            />
                            {title(row)} · {short(identity(row))}
                          </label>
                        ))}
                    </div>
                  </div>
                )}
                <details className="v04-json">
                  <summary>从完整 JSON 载入研究登记</summary>
                  <Field label="研究登记 JSON">
                    <textarea
                      className="code-editor"
                      rows={12}
                      value={studyText}
                      placeholder={pretty(study)}
                      onChange={(e) => setStudyText(e.target.value)}
                    />
                  </Field>
                  <Button
                    onClick={() => {
                      try {
                        setStudy(parseJSON(studyText, "研究登记"));
                        setStudyText("");
                        setNotice("已载入研究登记，请核对表单后提交。");
                      } catch (e) {
                        setError(e.message);
                      }
                    }}
                  >
                    载入到上方表单
                  </Button>
                </details>
                {researchType !== "factor" && (
                  <div className="v04-inset">
                    <h3>先检查一个业务日</h3>
                    <p className="small muted">
                      使用上方研究开始日，只核对当日输入、候选与退出逻辑。这个检查不代替完整回放，也不自动启用。
                    </p>
                    <Button
                      disabled={
                        busy || !strategyId || !datasetId || !study.start_date
                      }
                      onClick={() =>
                        act(async () => {
                          const result = await api("/v04/sample", {
                            strategy_id: strategyId,
                            dataset_id: datasetId,
                            date: study.start_date,
                          });
                          setSampleResult(result);
                          return result;
                        }, "单日样例验证已保存，请核对结果后再运行完整研究。")
                      }
                    >
                      验证研究开始日的策略样例
                    </Button>
                    {sampleResult && (
                      <JsonDetail
                        title="样例验证的完整输入与结果"
                        value={sampleResult}
                      />
                    )}
                  </div>
                )}
                <div className="form-footer">
                  <span className="small muted">
                    所有失败与未完成运行都保留，不自动采用。
                  </span>
                  <Button
                    primary
                    disabled={
                      busy ||
                      !datasetId ||
                      (researchType !== "factor" && !strategyId)
                    }
                    onClick={submitStudy}
                  >
                    登记并开始研究
                  </Button>
                </div>
              </Panel>
              }
              <V04DataUpdates
                datasets={list(state.datasets)}
                task={task}
                onTask={watchTask}
                onSaved={refresh}
                onUseDataset={(id) => {
                  setDatasetId(id);
                  setNotice(
                    "已选择此更新资料用于研究；覆盖和时点资格仍以保存记录为准。",
                  );
                }}
              />
              <Panel title="数据版本与明确覆盖范围">
                <RecordTable
                  rows={list(state.datasets)}
                  columns={[
                    {
                      key: "name",
                      title: "资料",
                      render: (_, row) => title(row),
                    },
                    {
                      key: "evidence_kind",
                      title: "证据等级",
                      render: (value, row) =>
                        label(value || row.dataset?.evidence_kind),
                    },
                    {
                      key: "id",
                      title: "版本",
                      render: (_, row) => short(identity(row)),
                    },
                    { key: "created_at", title: "保存时间" },
                  ]}
                />
                <details className="v04-json">
                  <summary>登记新资料或载入合成结构示例</summary>
                  <p className="small muted">
                    资料必须包含原始来源、历史成员范围、交易日历和按时点标记的行情。缺值保留；合成示例不构成真实市场证据。
                  </p>
                  <div className="actions">
                    <Button
                      disabled={!templates.demo_dataset}
                      onClick={() =>
                        setDatasetText(pretty(templates.demo_dataset))
                      }
                    >
                      载入合成结构示例
                    </Button>
                    <FileInput
                      caption="导入数据 JSON"
                      accept=".json,application/json"
                      onRead={(text) => {
                        parseJSON(text, "数据版本");
                        setDatasetText(text);
                      }}
                      onError={setError}
                    />
                  </div>
                  <Field label="完整数据对象">
                    <textarea
                      rows={16}
                      className="code-editor"
                      spellCheck={false}
                      value={datasetText}
                      onChange={(e) => setDatasetText(e.target.value)}
                    />
                  </Field>
                  <Button
                    disabled={busy || !datasetText.trim()}
                    onClick={() =>
                      act(async () => {
                        const result = await api("/v04/datasets", {
                          dataset: parseJSON(datasetText, "数据版本"),
                        });
                        setDatasetId(identity(result));
                        return result;
                      }, "数据版本已登记。范围与用途仍以研究覆盖报告为准。")
                    }
                  >
                    校验并保存数据版本
                  </Button>
                </details>
              </Panel>
            </>
          )}
          {tab === "macro" && (
            <>
              <div className="v04-note">
                宏观研究可以独立成立。观察期、公开时间、取得时间与修订版本分别记录；描述性结论不自动变成股票买入放行规则。
              </div>
              <div className="v04-columns">
                <Panel title="保存原始发布资料">
                  <div className="form-grid">
                    {[
                      ["series", "指标名称"],
                      ["period", "观察期"],
                      ["value", "发布数值"],
                      ["unit", "单位"],
                      ["published_at", "公开时间（含时区）"],
                      ["acquired_at", "实际取得时间（含时区）"],
                      ["revision", "修订版本"],
                      ["source_url", "原始发布页面"],
                    ].map(([key, text]) => (
                      <Field
                        key={key}
                        label={text}
                        hint={
                          key.endsWith("_at")
                            ? "例如 2026-10-14T09:30:00+08:00；无法证明时刻时不要编造。"
                            : undefined
                        }
                      >
                        <input
                          value={observation[key]}
                          onChange={(e) =>
                            setObservation({
                              ...observation,
                              [key]: e.target.value,
                            })
                          }
                        />
                      </Field>
                    ))}
                    <Field label="证据来源">
                      <select
                        value={observation.evidence_kind}
                        onChange={(e) =>
                          setObservation({
                            ...observation,
                            evidence_kind: e.target.value,
                          })
                        }
                      >
                        <option value="reconstructed">
                          今天取得历史发布资料
                        </option>
                        <option value="recorded">当时已取得并保存</option>
                        <option value="latest_series">最新修订序列探索</option>
                      </select>
                    </Field>
                    <Field label="原始发布文本" wide>
                      <textarea
                        rows={7}
                        value={observation.source_text}
                        onChange={(e) =>
                          setObservation({
                            ...observation,
                            source_text: e.target.value,
                          })
                        }
                      />
                    </Field>
                  </div>
                  <Button
                    onClick={() => {
                      const required = Object.values(observation).every(
                        (value) => String(value).trim(),
                      );
                      if (!required) {
                        setError(
                          "请补齐原件字段；无法确认的时刻不能用当前时间代替。",
                        );
                        return;
                      }
                      macroInputActive.current = true;
                      setObservations([...observations, copy(observation)]);
                      setNotice(
                        "已加入本次资料清单，提交研究后与原文一起保存。",
                      );
                    }}
                  >
                    加入本次资料清单
                  </Button>
                  <details className="v04-json">
                    <summary>从 JSON 批量导入原件</summary>
                    <Field label="宏观原件数组">
                      <textarea
                        rows={10}
                        className="code-editor"
                        value={observationText}
                        onChange={(e) => setObservationText(e.target.value)}
                      />
                    </Field>
                    <FileInput
                      caption="读取原件 JSON"
                      accept=".json,application/json"
                      onRead={(text) => {
                        parseJSON(text, "原件清单", true);
                        macroInputActive.current = true;
                        setObservationText(text);
                      }}
                      onError={setError}
                    />
                    <Button
                      onClick={() => {
                        try {
                          macroInputActive.current = true;
                          setObservations(
                            parseJSON(observationText, "原件清单", true),
                          );
                          setObservationText("");
                        } catch (e) {
                          setError(e.message);
                        }
                      }}
                    >
                      载入为本次清单
                    </Button>
                  </details>
                </Panel>
                <Panel title={`本次原件 · ${observations.length} 条`}>
                  {state.macro_sources.length>0 && <div>
                    <SelectRecords caption="从已保存的宏观来源载入" value={studySource} onChange={setStudySource} records={state.macro_sources} empty="选择一个来源版本"/>
                    <Button disabled={!studySource || busy} onClick={()=>{
                      const found=state.macro_sources.find(row=>identity(row)===studySource);
                      if(!found)return;
                      const key = ob => JSON.stringify([ob.series, ob.period, ob.revision]);
                      const all = new Map(observations.map(ob => [key(ob), ob]));
                      for (const source of found.observations) {
                        const original = Object.fromEntries(Object.keys(blankObservation).map(k => [k, source[k]]));
                        if (all.has(key(original)) && Object.keys(blankObservation).some(k => String(all.get(key(original))[k]) !== String(original[k]))) {
                          setError("本次清单与保存来源含有内容不同的同名原件。请先核对指标、观察期和修订号。");
                          return;
                        }
                        all.set(key(original), original);
                      }
                      macroInputActive.current = true;
                      setObservations([...all.values()]);setNotice("已加入原件清单，原有资料保留。");
                    }}>追加此来源的原件</Button>
                  </div>}
                  <RecordTable
                    rows={observations}
                    columns={[
                      { key: "series", title: "指标" },
                      { key: "period", title: "观察期" },
                      { key: "value", title: "值" },
                      { key: "published_at", title: "公开时间" },
                      { key: "evidence_kind", title: "证据", render: label },
                    ]}
                    empty="请在左侧录入原件，或从 JSON 导入。"
                  />
                  <JsonDetail
                    title="核对完整原文与修订记录"
                    value={observations}
                  />
                  <Button
                    disabled={!observations.length}
                    onClick={() => {macroInputActive.current = true; setObservations([]);}}
                  >
                    清空未提交清单
                  </Button>
                </Panel>
              </div>
              <Panel title="形成可反驳的宏观判断">
                <div className="form-grid">
                  {[
                    ["question", "研究问题"],
                    ["hypothesis", "可被否定的假设"],
                    ["control", "对照或参照"],
                    ["seen_history", "已看过的历史"],
                    ["selection_process", "资料与观察期的选取方式"],
                    ["as_of", "判断截至时点（含时区）"],
                    ["conclusion_policy", "结论形成方法"],
                    ["conclusion", "当前结论"],
                  ].map(([key, text]) => (
                    <Field key={key} label={text}>
                      <textarea
                        rows={2}
                        value={
                          typeof macroStudy[key] === "string"
                            ? macroStudy[key]
                            : pretty(macroStudy[key] ?? "")
                        }
                        onChange={(e) =>
                          setMacroStudy({
                            ...macroStudy,
                            [key]: e.target.value,
                          })
                        }
                      />
                    </Field>
                  ))}
                  {[
                    ["supporting_evidence", "支持证据（每行一条）"],
                    ["opposing_evidence", "反证与相反解释（每行一条）"],
                    ["limitations", "限制与尚待观察事项（每行一条）"],
                  ].map(([key, text]) => (
                    <Field key={key} label={text}>
                      <textarea
                        rows={4}
                        value={list(macroStudy[key])
                          .map((item) =>
                            typeof item === "string" ? item : pretty(item),
                          )
                          .join("\n")}
                        onChange={(e) =>
                          setMacroStudy({
                            ...macroStudy,
                            [key]: e.target.value.split("\n"),
                          })
                        }
                      />
                    </Field>
                  ))}
                </div>
                <JsonDetail
                  title="核对交易收益等不适用字段及完整登记"
                  value={macroStudy}
                />
                <details className="v04-json">
                  <summary>载入完整宏观登记 JSON</summary>
                  <Field label="宏观研究登记">
                    <textarea
                      className="code-editor"
                      rows={12}
                      value={macroStudyText}
                      placeholder={pretty(macroStudy)}
                      onChange={(e) => setMacroStudyText(e.target.value)}
                    />
                  </Field>
                  <Button
                    onClick={() => {
                      try {
                        macroInputActive.current = true;
                        setMacroStudy(
                          parseJSON(macroStudyText, "宏观研究登记"),
                        );
                        setMacroStudyText("");
                      } catch (e) {
                        setError(e.message);
                      }
                    }}
                  >
                    载入到上方表单
                  </Button>
                </details>
                <div className="form-footer">
                  <span className="small muted">
                    支持与反证同时保存；不自动采用交易规则。
                  </span>
                  <Button
                    primary
                    disabled={busy || !observations.length}
                    onClick={() => {
                      const registered = { ...macroStudy };
                      for (const key of [
                        "supporting_evidence",
                        "opposing_evidence",
                        "limitations",
                      ])
                        registered[key] = list(registered[key]).filter(
                          (item) => typeof item !== "string" || item.trim(),
                        );
                      startResearch({
                        type: "macro",
                        observations,
                        study: registered,
                      });
                    }}
                  >
                    保存原件并开始宏观研究
                  </Button>
                </div>
              </Panel>
              <V04MacroRules
                observations={observations}
                sources={list(state.macro_sources)}
                rules={list(state.macro_rules)}
                onSaved={refresh}
              />
            </>
          )}
          {tab === "daily" && (
            <AccountSections active={dailySection} onSelect={chooseSection}>
              {dailySection!=="schedule" && <Panel title="当前模拟账户"><SelectRecords caption="按账户查看" value={accountId} onChange={selectAccount} records={list(state.accounts)} empty="选择账户"/>
                {!state.accounts.length && <p>尚无已建立的模拟账户。<Button onClick={()=>chooseSection("account")}>建立模拟账户</Button></p>}
                {account && <p>现金 {account.cash} 元 · 持仓批次 {list(account.lots).length} · 已保留每日记录 {list(account.daily).length}</p>}
              </Panel>}
              {dailySection==="account" && <>
              <div className="v04-note">
                这里是模拟账户。账户、执行日和已提交计划共用现金、股份与名额预留；卖出预计回款不能为同批买入融资。发布后不缩量、不递补。
              </div>
              <div className="v04-columns">
                <Panel title="建立新的模拟账户">
                  <div className="form-grid">
                    <Field label="账户名称 / 标识">
                      <input
                        value={newAccountId}
                        onChange={(e) => setNewAccountId(e.target.value)}
                        placeholder="例如 research-2026-01"
                      />
                    </Field>
                    <Field label="初始现金">
                      <input
                        value={newAccountCash}
                        onChange={(e) => setNewAccountCash(e.target.value)}
                      />
                    </Field>
                    <SelectRecords
                      caption="采用的入场策略版本"
                      value={newStrategyId}
                      onChange={setNewStrategyId}
                      records={list(state.strategies)}
                    />
                    <Field label="账户用途">
                      <select
                        value={accountMode}
                        onChange={(e) => setAccountMode(e.target.value)}
                      >
                        <option value="historical_replay">
                          历史回放，按历史业务时点验证
                        </option>
                        <option value="live">
                          今后逐日模拟，按真实提交时刻验证
                        </option>
                      </select>
                    </Field>
                    <Field label="此账户的宏观与微观关系">
                      <select
                        value={macroMode}
                        onChange={(e) => setMacroMode(e.target.value)}
                      >
                        <option value="independent">
                          独立：按微观自身规则运行
                        </option>
                        <option value="linked">
                          联动：绑定宏观规则后核验放行
                        </option>
                      </select>
                    </Field>
                    <Field
                      label="新模拟账户的分红税务政策"
                      hint="这是模拟计算的明确假设，不声明你的实际税务身份。旧账户不会因此改变。"
                    >
                      <select
                        value={corporatePolicy}
                        onChange={(event) =>
                          setCorporatePolicy(event.target.value)
                        }
                      >
                        <option value="cn_individual_a_share">
                          普通流通A股个人税制
                        </option>
                        <option value="explicit_net">
                          只使用有原始依据的明确税后金额
                        </option>
                      </select>
                    </Field>
                    {macroMode === "linked" && (
                      <SelectRecords
                        caption="明确绑定的宏观规则版本"
                        value={macroRule}
                        onChange={setMacroRule}
                        records={list(state.macro_rules)}
                      />
                    )}
                  </div>
                  <p className="small muted">
                    这是明确采用到新账户的操作。后续新版本只能影响其负责的新批次，已有股份的退出归属保留。
                  </p>
                  <Button
                    primary
                    disabled={
                      busy ||
                      !newStrategyId ||
                      !newAccountId.trim() ||
                      (macroMode === "linked" && !macroRule)
                    }
                    onClick={() =>
                      act(async () => {
                        const result = await api("/v04/accounts", {
                          account_id: newAccountId.trim(),
                          initial_cash: newAccountCash,
                          strategy_id: newStrategyId,
                          mode: accountMode,
                          micro_mode: macroMode,
                          corporate_policy: { tax_profile: corporatePolicy },
                          ...(macroMode === "linked"
                            ? { macro_rule_id: macroRule }
                            : {}),
                        });
                        selectAccount(
                          result.account_id ||
                            identity(result) ||
                            newAccountId.trim(),
                        );
                        setAccount(result);
                        return result;
                      }, "模拟账户已建立，并绑定所选策略版本。")
                    }
                  >
                    采用所选版本并建立账户
                  </Button>
                </Panel>
                <Panel title="检查已有账户">
                  <SelectRecords
                    caption="模拟账户"
                    value={accountId}
                    onChange={selectAccount}
                    records={list(state.accounts)}
                  />
                  <Button
                    disabled={busy || !accountId}
                    onClick={() => inspectAccount()}
                  >
                    读取批次、待卖与预留
                  </Button>
                  {account && (
                    <>
                      <div className="v04-summary">
                        <span>
                          现金{" "}
                          <b>
                            {account.cash ??
                              account.account?.cash ??
                              "见完整记录"}
                          </b>
                        </span>
                        <span>
                          用途{" "}
                          <b>{label(account.mode || account.account?.mode)}</b>
                        </span>
                      </div>
                      <h3>持仓批次</h3>
                      <RecordTable rows={list(account.lots)} empty="当前没有持仓。"
                        columns={[{key:"security_id",title:"股票"},{key:"quantity",title:"股数"},{key:"buy_date",title:"买入日"},
                          {key:"strategy_version",title:"入场策略版本",render:short},{key:"exit_version",title:"退出版本",render:short}]} />
                      <h3>尚待卖出的指令</h3>
                      <RecordTable rows={Object.values(account.pending_sells || {})} empty="当前没有待卖指令。"
                        columns={[{key:"security_id",title:"股票"},{key:"quantity",title:"股数"},{key:"lot_id",title:"持仓批次",render:short},
                          {key:"status",title:"状态",render:label}]} />
                      <JsonDetail
                        title="账户完整状态与批次归属"
                        value={account}
                      />
                      <Button
                        onClick={() =>
                          downloadJSON(`account-${accountId}.json`, account)
                        }
                      >
                        导出账户完整记录
                      </Button>
                    </>
                  )}
                </Panel>
              </div>
              <Panel title="安排后续策略版本与暂停">
                <p>当前账户 {accountId || "尚未选择"} · 生效日 {effectiveDate || "尚未选择"}。</p>
                <div className="form-grid">
                  <SelectRecords
                    caption="要变更的账户"
                    value={accountId}
                    onChange={selectAccount}
                    records={list(state.accounts)}
                  />
                  <Field label="本次操作">
                    <select
                      value={activationAction}
                      onChange={(e) => setActivationAction(e.target.value)}
                    >
                      <option value="activate">启用或恢复所选版本</option>
                      <option value="pause">暂停新增机会</option>
                      <option value="rollback">回滚到已保存的旧版本</option>
                    </select>
                  </Field>
                  {activationAction !== "pause" && (
                    <SelectRecords
                      caption="同一规则家族内的版本"
                      value={activationId}
                      onChange={setActivationId}
                      records={list(state.strategies).filter(row=>!account || row.definition?.family_id===account.strategy_family_id)}
                    />
                  )}
                  <Field label="从哪个信号日开始生效">
                    <input
                      type="date"
                      value={effectiveDate}
                      onChange={(e) => setEffectiveDate(e.target.value)}
                    />
                  </Field>
                  <Field label="变更原因" wide>
                    <textarea
                      rows={3}
                      value={activationReason}
                      onChange={(e) => setActivationReason(e.target.value)}
                      placeholder="说明新证据、调整目的或暂停原因。"
                    />
                  </Field>
                </div>
                <p className="small muted">
                  变更只影响生效日之后负责的新信号；旧持仓继续执行其原来绑定的退出规则。暂停只停止新增机会，已有批次管理和有效待卖仍继续。
                </p>
                <Button
                  disabled={
                    busy ||
                    !accountId ||
                    !effectiveDate ||
                    !activationReason.trim() ||
                    (activationAction !== "pause" && !activationId)
                  }
                  onClick={() =>
                    act(async () => {
                      const result = await api(
                        `/v04/accounts/${encodeURIComponent(accountId)}/activation`,
                        {
                          action: activationAction,
                          ...(activationAction !== "pause"
                            ? { strategy_id: activationId }
                            : {}),
                          effective_date: effectiveDate,
                          reason: activationReason.trim(),
                        },
                      );
                      setActivationResult(result);
                      setAccount(
                        await api(
                          `/v04/accounts/${encodeURIComponent(accountId)}`,
                        ),
                      );
                      return result;
                    }, "版本变更事件已保存。后续信号按生效日期处理，旧批次规则保留。")
                  }
                >
                  保存这项生效安排
                </Button>
                {activationResult && (
                  <JsonDetail title="本次变更事件" value={activationResult} />
                )}
                {account?.activations && (
                  <JsonDetail
                    title="该账户全部启用、暂停与回滚历史"
                    value={account.activations}
                  />
                )}
              </Panel>
              </>}
              {dailySection==="today" && <>
              <Panel title="生成并提交每日计划">
                <p>提交对象　{accountId || "尚未选择账户"} · 信号日 {signalDate || "尚未选择"}。该日已生效的计划继续有效。</p>
                <div className="form-grid">
                  <SelectRecords
                    caption="账户"
                    value={accountId}
                    onChange={selectAccount}
                    records={list(state.accounts)}
                  />
                  <div className="field"><b>该业务日生效的策略版本</b>
                    <span>{effectiveError || (activePlan ? title(state.strategies.find(x=>identity(x)===activePlan.strategy_id))+" · "+short(activePlan.strategy_id)+(activePlan.paused?" · 暂停新增，继续已有持仓管理":"") : "先选择账户和信号日。")}</span></div>
                  <SelectRecords
                    caption="截至判断时点可用的数据版本"
                    value={planDataset}
                    onChange={setPlanDataset}
                    records={list(state.datasets)}
                  />
                  <Field label="信号日 T">
                    <input
                      type="date"
                      value={signalDate}
                      onChange={(e) => {setSignalDate(e.target.value); rememberAccount({date:e.target.value});}}
                    />
                  </Field>
                  <div className="v04-note">
                    账户关系固定为：
                    {(list(state.accounts).find(
                      (r) => identity(r) === accountId,
                    )?.micro_mode || "independent") === "linked"
                      ? "宏观联动。服务器使用该账户绑定规则核验原件；未放行时仍管理旧仓。"
                      : "独立运行。微观按自身规则判断。"}
                  </div>
                  {(list(state.accounts).find((r) => identity(r) === accountId)
                    ?.micro_mode || "independent") === "linked" && (
                    <SelectRecords
                      caption="用于本次宏观核验的已保存原件版本"
                      value={macroSourceId}
                      onChange={setMacroSourceId}
                      records={list(state.macro_sources)}
                      empty="未选择时保持等待宏观资料"
                    />
                  )}
                </div>
                <p className="small muted">
                  生成即提交本次计划。今后逐日模拟账户由服务器核验真实提交完成时间；超过截止只保留分析，不能倒填有效订单。宏观未放行时，已有持仓的退出仍独立处理。
                </p>
                <Button
                  primary
                  disabled={
                    busy ||
                    !accountId ||
                    !activePlan?.strategy_id ||
                    !planDataset ||
                    !signalDate
                  }
                  onClick={() =>
                    act(async () => {
                      const result = await api("/v04/daily", {
                        account_id: accountId,
                        strategy_id: activePlan.strategy_id,
                        dataset_id: planDataset,
                        date: signalDate,
                        ...(macroSourceId
                          ? { macro_source_id: macroSourceId }
                          : {}),
                      });
                      setDailyResult(null);
                      return watchTask(result);
                    }, "每日任务已入队。是否有效提交、哪些指令被阻断，以任务完成后的保存记录为准。")
                  }
                >
                  生成并提交该日计划
                </Button>
                {dailyResult && (
                  <>
                    {dailyResult.kind === "v04_daily" && onNavigate && (
                      <Button onClick={() => onNavigate("picks", {record: dailyResult.id})}>
                        查看这条记录的选股与 K 线
                      </Button>
                    )}
                    <DailyEvidence result={dailyResult} />
                    <JsonDetail
                      title="核对本次计划、阻断原因与提交证明"
                      value={dailyResult}
                    />
                    {dailyResult.kind === "v04_daily" && (
                      <V04DailyViews
                        key={dailyResult.id}
                        dailyId={dailyResult.id}
                        onExport={async (path, filename) => {
                          const response = await exportResponse(path);
                          const count =
                            response.headers.get("X-Export-Row-Count");
                          saveBlob(filename, await response.blob());
                          return count;
                        }}
                      />
                    )}
                  </>
                )}
                <h3>该账户已保存的每日计算</h3>
                <RecordTable
                  rows={list(account?.daily)}
                  columns={[
                    {
                      key: "date",
                      title: "信号日",
                      render: (v, row) => (
                        <button
                          className="table-link"
                          disabled={busy}
                          onClick={() =>
                            act(async () => {
                              const detail = await api(
                                `/v04/daily/${encodeURIComponent(row.id)}`,
                              );
                              setDailyResult(detail);
                            })
                          }
                        >
                          {v}
                        </button>
                      ),
                    },
                    { key: "status", title: "提交状态", render: label },
                    {
                      key: "evaluation",
                      title: "扫描与资料状态",
                      render: (v) => label(v?.status),
                    },
                    {
                      key: "unknown_constraint_count",
                      title: "未知约束数量",
                      render: (v) => v ?? "尚未记录",
                    },
                  ]}
                />
              </Panel>
              <Panel title="核对执行日并模拟成交">
                <p className="v04-note">账户 {accountId || "尚未选择"} · 执行日 {executionDate || "尚未选择"}。提交后按当时市场规则核验已发布的冻结指令，成交会改变模拟账户的现金和持仓。</p>
                <div className="form-grid">
                  <Field label="执行日 E">
                    <input
                      type="date"
                      value={executionDate}
                      onChange={(e) => {setExecutionDate(e.target.value); rememberAccount({execution:e.target.value});}}
                    />
                  </Field>
                  <SelectRecords
                    caption="用于核验成交条件的数据版本"
                    value={openingDataset}
                    onChange={setOpeningDataset}
                    records={list(state.datasets)}
                  />
                </div>
                <p className="small muted">
                  只处理该账户在此前有效提交的固定指令。开盘新信息只用于核验执行条件，不能补选、重算买量或使用同批卖出回款。
                </p>
                <Button
                  disabled={busy || !accountId || !openingDataset || !executionDate}
                  onClick={() =>
                    act(async () => {
                      const result = await api("/v04/execute", {
                        account_id: accountId,
                        dataset_id: openingDataset,
                        date: executionDate,
                      });
                      setDailyResult(null);
                      return watchTask(result);
                    }, "模拟执行已入队。完成后核对成交、失败、待卖延续和账户变化。")
                  }
                >
                  执行已冻结指令并检查账户
                </Button>
              </Panel>
              </>}
              {dailySection==="events" && <>
              <Panel title="有原始依据的账户事件与纠错">
                <V04CorporateActions
                  accountId={accountId}
                  datasetId={openingDataset || planDataset}
                  onSaved={() => inspectAccount(accountId)}
                />
                <p className="small muted">
                  分红权利确认与现金到账分别记录；送股或拆并股必须指出受影响批次。发现错误时保留原记录与复算差异，只阻断错误指令，取消不产生截止后的补发权。
                </p>
                <details className="v04-json">
                  <summary>登记已核实的分红、送股或拆并股</summary>
                  <Field
                    label="本次处理的唯一标识"
                    hint="同一事件重试沿用此标识，避免重复入账。"
                  >
                    <input
                      value={eventKey}
                      onChange={(e) => setEventKey(e.target.value)}
                    />
                  </Field>
                  <Field
                    label="事件与原始依据 JSON"
                    hint="须包含 kind、event_id、security_id、date、source_refs 及对应权益或付款信息。"
                  >
                    <textarea
                      className="code-editor"
                      rows={12}
                      value={eventText}
                      onChange={(e) => setEventText(e.target.value)}
                    />
                  </Field>
                  <Button
                    disabled={
                      busy ||
                      !accountId ||
                      !eventKey.trim() ||
                      !eventText.trim()
                    }
                    onClick={() =>
                      act(async () => {
                        const result = await api(
                          `/v04/accounts/${encodeURIComponent(accountId)}/events`,
                          {
                            business_event_id: eventKey.trim(),
                            event: parseJSON(eventText, "账户事件"),
                          },
                        );
                        setAccount(
                          await api(
                            `/v04/accounts/${encodeURIComponent(accountId)}`,
                          ),
                        );
                        setDailyResult(result);
                        return result;
                      }, "有来源的账户事件已保存，完整账户可复算核对。")
                    }
                  >
                    登记核实后的账户事件
                  </Button>
                </details>
                <details className="v04-json">
                  <summary>记录复算差异并阻断错误的未执行指令</summary>
                  <Field
                    label="纠错说明与差异 JSON"
                    hint={
                      '包含 order_ids、reason、evidence、affected_ids、replacement_id 和 differences；差异中保留原值与修正值。局部行情错误可增加 scope，例如 {"security_ids":["证券身份"],"dates":["2026-02-03"],"fields":["close"]}；省略表示已确认整个所选记录错误。'
                    }
                  >
                    <textarea
                      className="code-editor"
                      rows={12}
                      value={correctionText}
                      onChange={(e) => setCorrectionText(e.target.value)}
                    />
                  </Field>
                  <Button
                    disabled={busy || !accountId || !correctionText.trim()}
                    onClick={() =>
                      act(async () => {
                        const correction = parseJSON(
                          correctionText,
                          "纠错记录",
                        );
                        const result = await api("/v04/corrections", {
                          ...correction,
                          account_id: accountId,
                        });
                        setAccount(
                          await api(
                            `/v04/accounts/${encodeURIComponent(accountId)}`,
                          ),
                        );
                        setDailyResult(result);
                        return result;
                      }, "纠错及阻断结果已保存，原记录保留；没有追加补发授权。")
                    }
                  >
                    保存纠错并阻断所列错误指令
                  </Button>
                </details>
              </Panel>
              <Panel title="受控账户更正">
                <V04Reconciliation
                  key={accountId}
                  accountId={accountId}
                  onSaved={async () => {
                    setAccount(
                      await api(
                        `/v04/accounts/${encodeURIComponent(accountId)}`,
                      ),
                    );
                    await refresh();
                  }}
                />
              </Panel>
              </>}
              {dailySection==="schedule" && <V04Schedule
                accounts={list(state.accounts)}
                datasets={list(state.datasets)}
              />}
            </AccountSections>
          )}
          {tab === "reports" && (
            <>
              <Panel
                title="已保存的研究与运行记录"
                aside={
                  <Button
                    disabled={busy || !filteredReports.length}
                    onClick={() =>
                      act(async () => {
                        const query = new URLSearchParams({
                          ids: filteredReports.map(identity).join(","),
                        });
                        downloadSaved(`/v04/run-export?${query}`);
                      }, "已开始下载当前筛选下所有完整报告，完成情况请查看浏览器下载记录。")
                    }
                  >
                    导出全部筛选记录
                  </Button>
                }
              >
                <div className="form-grid">
                  <Field label="按名称、版本或状态查找">
                    <input
                      value={reportSearch}
                      onChange={(e) => setReportSearch(e.target.value)}
                      placeholder="输入名称或版本片段"
                    />
                  </Field>
                  <Field label="研究类型">
                    <select
                      value={reportType}
                      onChange={(e) => setReportType(e.target.value)}
                    >
                      <option value="">全部类型</option>
                      <option value="factor">单因子</option>
                      <option value="backtest">策略回放</option>
                      <option value="compare">作用比较</option>
                      <option value="macro">独立宏观</option>
                    </select>
                  </Field>
                </div>
                <RecordTable
                  rows={filteredReports}
                  columns={[
                    {
                      key: "id",
                      title: "记录",
                      render: (_, row) => (
                        <button
                          className="table-link"
                          onClick={() => viewReport(row)}
                        >
                          {title(row)}
                        </button>
                      ),
                    },
                    {
                      key: "type",
                      title: "研究类型",
                      render: (_, row) =>
                        label(row.type || row.run_kind || row.research_type),
                    },
                    {
                      key: "status",
                      title: "研究状态",
                      render: (value, row) =>
                        `${label(value || row.result?.status)}${row.review_required ? " · 输入有纠错，需复核" : ""}`,
                    },
                    { key: "created_at", title: "保存时间" },
                  ]}
                  empty="尚无匹配记录。研究任务完成后在这里保留完整报告。"
                />
              </Panel>
              <Panel title="全部任务历史，包括阻断与技术重试">
                <RecordTable
                  rows={list(state.tasks)}
                  columns={[
                    {
                      key: "id",
                      title: "任务",
                      render: (id) => (
                        <button
                          className="table-link"
                          onClick={() =>
                            act(async () => {
                              const current = await api(
                                `/tasks/${encodeURIComponent(id)}`,
                              );
                              setTask(current);
                              return current;
                            })
                          }
                        >
                          {short(id)}
                        </button>
                      ),
                    },
                    { key: "kind", title: "类型" },
                    { key: "status", title: "状态", render: label },
                    { key: "message", title: "说明" },
                    {
                      key: "recovery_action",
                      title: "恢复",
                      render: (_, row) =>
                        [
                          "interrupted",
                          "failed",
                          "cancelled",
                          "blocked",
                        ].includes(row.status) ? (
                          <Button
                            disabled={busy}
                            onClick={() =>
                              act(
                                async () =>
                                  watchTask(
                                    await api(
                                      `/tasks/${encodeURIComponent(row.id)}/retry`,
                                      {},
                                    ),
                                  ),
                                "已登记为原任务的技术重试，原失败记录保留。",
                              )
                            }
                          >
                            技术重试
                          </Button>
                        ) : row.status === "queued" ||
                          row.status === "running" ? (
                          <Button
                            disabled={busy}
                            onClick={() =>
                              act(async () => {
                                const result = await api(
                                  `/tasks/${encodeURIComponent(row.id)}/cancel`,
                                  {},
                                );
                                setTask(result);
                                return result;
                              }, "取消请求已登记，任务状态以服务端保存记录为准。")
                            }
                          >
                            取消任务
                          </Button>
                        ) : (
                          "—"
                        ),
                    },
                  ]}
                />
                {task && (
                  <JsonDetail title="当前选中任务及错误详情" value={task} />
                )}
              </Panel>
              {outcome && (
                <Panel
                  title="报告详情"
                  aside={
                    <div className="actions"><ResearchReportDownload key={identity(report)} source="v04" identity={identity(report)} title={report.request?.study?.question} status={report.status} />
                      <Button
                      disabled={busy}
                      onClick={() =>
                        act(async () => {
                          downloadSaved(
                            `/v04/runs/${encodeURIComponent(identity(report))}/export?table=all`,
                          );
                        }, "已开始下载完整报告，完成情况请查看浏览器下载记录。")
                      }
                    >
                      单独下载原始报告 JSON
                    </Button></div>
                  }
                >
                  <div className="v04-summary">
                    <span>
                      研究状态 <b>{label(outcome.status)}</b>
                    </span>
                    <span>
                      证据等级 <b>{label(reportEvidence)}</b>
                    </span>
                    <span>
                      范围是否完整{" "}
                      <b>
                        {outcome.full_declared_scope_complete === true
                          ? "已证明完整"
                          : outcome.full_declared_scope_complete === false
                            ? "未证明完整"
                            : "见登记与覆盖"}
                      </b>
                    </span>
                  </div>
                  {report.review_required && (
                    <p className="notice danger" role="alert">
                      这份研究引用的输入或规则已有纠错记录，需要重新核对。原结果保留供追溯，不能继续作为未受影响的依据。
                    </p>
                  )}
                  {list(report.correction_ids).length > 0 && (
                    <JsonDetail
                      title="影响本次研究的纠错记录"
                      value={{ correction_ids: report.correction_ids }}
                    />
                  )}
                  {report.replay_of && (
                    <div className="v04-note">
                      <p>
                        本次是对已保存研究的离线复算，原记录为{" "}
                        {short(report.replay_of)}。
                      </p>
                      <p>
                        程序源码是否相同：
                        {report.replay_comparison?.same_source_code === true
                          ? "相同"
                          : report.replay_comparison?.same_source_code === false
                            ? "不同，按当前程序重新计算"
                            : "未核验"}
                        ； Python、数据库运行库与机器架构：
                        {report.replay_comparison?.same_environment === true
                          ? "记录相同"
                          : report.replay_comparison?.same_environment === false
                            ? "记录不同"
                            : "未核验"}
                        。
                      </p>
                      <p>
                        章节核对：
                        {Object.keys(
                          report.replay_comparison?.sections_equal || {},
                        ).length
                          ? Object.entries(
                              report.replay_comparison.sections_equal,
                            )
                              .map(
                                ([key, equal]) =>
                                  `${replaySectionLabel(key)}：${equal === true ? "相同" : "存在差异"}`,
                              )
                              .join("；")
                          : "没有可用的章节核对记录，不能据此声称完全一致"}
                        。
                      </p>
                      {(report.replay_comparison?.python_execution_evidence
                        ?.available === true ||
                        report.replay_comparison?.python_execution_evidence
                          ?.valid === false) && (
                        <div className="v04-note">
                          <p>
                            Python 调用记录：原研究{" "}
                            {report.replay_comparison.python_execution_evidence
                              .invocation_counts?.original ?? "未核验"}{" "}
                            次，本次{" "}
                            {report.replay_comparison.python_execution_evidence
                              .invocation_counts?.replayed ?? "未核验"}{" "}
                            次；记录完整性与格式
                            {report.replay_comparison.python_execution_evidence
                              .valid === true
                              ? "已核验"
                              : "未通过核验"}
                            {report.replay_comparison.python_execution_evidence
                              .invocation_counts_complete === false &&
                              "；调用清单尚未核全，以上仅为已读到的数量"}
                            。
                          </p>
                          <p>
                            业务结果：
                            {replayEqualityLabel(
                              report.replay_comparison.python_execution_evidence
                                .business_equal,
                            )}
                            ；固定运行约束：
                            {replayEqualityLabel(
                              report.replay_comparison.python_execution_evidence
                                .stable_contract_equal,
                            )}
                            ；原始输入摘要：
                            {replayEqualityLabel(
                              report.replay_comparison.python_execution_evidence
                                .raw_inputs_equal,
                            )}
                            ；输出摘要：
                            {replayEqualityLabel(
                              report.replay_comparison.python_execution_evidence
                                .raw_outputs_equal,
                            )}
                            ；传输摘要：
                            {replayEqualityLabel(
                              report.replay_comparison.python_execution_evidence
                                .raw_wire_equal,
                            )}
                            。
                          </p>
                          <p>
                            业务结果相同，不代表原始输入和输出的每个字节相同。
                            时间、内存用量等逐次记录保留在下方明细；摘要有差异时，需结合原始记录核对原因。
                          </p>
                        </div>
                      )}
                      <Button
                        disabled={busy}
                        onClick={() => viewReport({ id: report.replay_of })}
                      >
                        查看原研究
                      </Button>
                      <JsonDetail
                        title="离线复算关联与核对明细"
                        value={report.replay_comparison}
                      />
                    </div>
                  )}
                  <p className="v04-note">
                    离线复算使用本次保存的资料、规则和研究登记，另存运行记录。程序版本若已改变，会明确标为当前程序重新计算；不会把它称为原环境的完全复现。
                  </p>
                  <div className="v04-actions">
                    <Button
                      disabled={busy}
                      onClick={() =>
                        act(
                          async () =>
                            watchTask(
                              await api(
                                `/v04/runs/${encodeURIComponent(identity(report))}/replay`,
                                {},
                              ),
                            ),
                          "已按本次保存输入登记离线复算，结果另存并保留原研究关联。",
                        )
                      }
                    >
                      按保存输入离线复算
                    </Button>
                  </div>
                  <details className="v04-json">
                    <summary>按结果表、证券和状态导出全部筛选行</summary>
                    <div className="form-grid">
                      <Field label="结果表">
                        <select
                          value={exportTable}
                          onChange={(e) => setExportTable(e.target.value)}
                        >
                          {[
                            ["rows", "因子与标签"],
                            ["fills", "成交"],
                            ["equity_curve", "账户净值"],
                            ["base_hits", "基础命中"],
                            ["candidate_trace", "最终候选与排除"],
                            ["exit_checks", "退出检查"],
                            ["position_management", "持仓管理"],
                          ].map(([key, text]) => (
                            <option key={key} value={key}>
                              {text}
                            </option>
                          ))}
                        </select>
                      </Field>
                      <Field label="证券身份（留空为全部）">
                        <input
                          value={exportSecurity}
                          onChange={(e) => setExportSecurity(e.target.value)}
                        />
                      </Field>
                      <Field label="状态（留空为全部）">
                        <input
                          value={exportStatus}
                          onChange={(e) => setExportStatus(e.target.value)}
                          placeholder="例如 known、missing、warmup"
                        />
                      </Field>
                    </div>
                    <Button
                      disabled={busy}
                      onClick={() =>
                        act(async () => {
                          const query = new URLSearchParams({
                            table: exportTable,
                          });
                          if (exportStatus.trim())
                            query.set("status", exportStatus.trim());
                          if (exportSecurity.trim())
                            query.set("security_id", exportSecurity.trim());
                          downloadSaved(
                            `/v04/runs/${encodeURIComponent(identity(report))}/export?${query}`,
                          );
                        }, "已开始下载全部筛选行，完成情况请查看浏览器下载记录。")
                      }
                    >
                      导出完整筛选表 CSV
                    </Button>
                  </details>
                  <V04ReportViews report={report} />
                  {report.type !== "macro" && <V04SavedRows report={report} />}
                  {Array.isArray(outcome.observations) && (
                    <>
                      <h3>宏观原件的观察期与可用时点</h3>
                      <RecordTable
                        rows={outcome.observations}
                        columns={[
                          { key: "series", title: "指标" },
                          { key: "period", title: "观察期" },
                          { key: "value", title: "观测值" },
                          { key: "unit", title: "单位" },
                          { key: "published_at", title: "公开时间" },
                          { key: "acquired_at", title: "取得时间" },
                          { key: "revision", title: "修订版本" },
                          {
                            key: "evidence_kind",
                            title: "证据等级",
                            render: label,
                          },
                          { key: "source_url", title: "来源位置" },
                        ]}
                      />
                      <JsonDetail
                        title="各判断日实际选用的宏观版本"
                        value={outcome.as_of_observations}
                      />
                    </>
                  )}
                  <V04Correction
                    report={report}
                    onSaved={async () => {
                      await refresh();
                      setReport(
                        await api(
                          `/v04/runs/${encodeURIComponent(identity(report))}`,
                        ),
                      );
                    }}
                  />
                  <V04Conclusion
                    runId={identity(report)}
                    records={list(state.conclusions)}
                    onSaved={refresh}
                  />
                  {outcome.conclusion && (
                    <p className="v04-conclusion">
                      {typeof outcome.conclusion === "string"
                        ? outcome.conclusion
                        : pretty(outcome.conclusion)}
                    </p>
                  )}
                  {outcome.coverage && (
                    <JsonDetail
                      title="应纳分母、字段覆盖和缺失原因"
                      value={outcome.coverage}
                    />
                  )}
                  {outcome.registration && (
                    <JsonDetail
                      title="问题、假设、已见历史与预先登记"
                      value={outcome.registration}
                    />
                  )}
                  {outcome.diagnostics && (
                    <>
                      <p className="v04-note">
                        相关系数和分组收益属于标签诊断，不是账户净收益；同日股票和重叠观察窗口并非独立样本。
                      </p>
                      <JsonDetail
                        title="相关、分组、排名稳定性与样本依赖"
                        value={{
                          diagnostics: outcome.diagnostics,
                          rank_stability: outcome.rank_stability,
                        }}
                      />
                    </>
                  )}
                  {Array.isArray(outcome.rows) && (
                    <RecordTable
                      rows={outcome.rows}
                      columns={[
                        { key: "date", title: "信号日" },
                        { key: "security_id", title: "证券" },
                        {
                          key: "factor_status",
                          title: "因子状态",
                          render: label,
                        },
                        { key: "factor_value", title: "因子值" },
                        {
                          key: "label_status",
                          title: "标签状态",
                          render: label,
                        },
                        { key: "label_value", title: "标签收益" },
                        { key: "factor_reason", title: "因子缺失原因" },
                        { key: "label_reason", title: "标签说明" },
                      ]}
                    />
                  )}
                  {outcome.supporting_evidence && (
                    <div className="v04-columns">
                      <div>
                        <h3>支持证据</h3>
                        <ul>
                          {list(outcome.supporting_evidence).map((item, i) => (
                            <li key={i}>
                              {typeof item === "string" ? item : pretty(item)}
                            </li>
                          ))}
                        </ul>
                      </div>
                      <div>
                        <h3>反证与局限</h3>
                        <ul>
                          {[
                            ...list(outcome.opposing_evidence),
                            ...list(outcome.limitations),
                          ].map((item, i) => (
                            <li key={i}>
                              {typeof item === "string" ? item : pretty(item)}
                            </li>
                          ))}
                        </ul>
                      </div>
                    </div>
                  )}
                  <JsonDetail
                    title="全部输入版本、结果、批次与复算依据"
                    value={report}
                  />
                </Panel>
              )}
            </>
          )}
        </>
      )}
    </div>
  );
}
