import { ResearchReportDownload } from "./ResearchReportDownload.jsx";
import React, { useEffect, useRef, useState } from "react";
import { api } from "./api.js";
import "./DailyBacktests.css";
import { DailyRunDetails, ResearchConclusion } from "./DailyRunDetails.jsx";
import { DailyFactorLayers } from "./DailyFactorLayers.jsx";
import { DailyFactorStudy, FactorResult } from "./DailyFactorStudy.jsx";
import { DailyStrategyLibrary, DailyRulePreview } from "./DailyStrategyLibrary.jsx";
import { DailyFactorTrace } from "./DailyResearchChart.jsx";

const active = (run) => ["queued", "running", "cancelling"].includes(run.status);
const labels = { queued: "等待执行", running: "运行中", cancelling: "正在停止", completed: "已完成", blocked: "需要补充数据", failed: "未完成", cancelled: "已停止", interrupted: "已中断" };
const percent = (value) => value == null ? "—" : `${(Number(value) * 100).toFixed(2)}%`;
const files = { "results.zip": "完整结果 ZIP", "report-run.json": "完整结果", "run_manifest.json": "复核清单", "daily-run.jsonl": "每日资产", "trades-run.jsonl": "逐笔成交", "closed-trades-run.jsonl": "已结束持仓盈亏", "open-positions-run.jsonl": "未结束持仓", "corporate-run.jsonl": "分红与送转", "resolved-strategy-run.json": "本次策略", "execution-config-run.json": "执行规则", "final-account-run.json": "期末账户", "data-inventory-run.json": "数据清单", "code-inventory-run.json": "代码清单", "market-rules-run.json": "市场规则", "plans-run.json": "逐日计划摘要", "decisions-run.jsonl": "逐日决策证据", "execution-outcomes-run.jsonl": "成交与未成交原因", "preflight-run.json": "数据检查报告", "verification.json": "独立核账报告" };

function EquityCurve({ identity }) {
  const [rows, setRows] = useState([]);
  useEffect(() => {
    let current = true;
    setRows([]);
    api(`/daily-backtests/${identity}/curve`).then((value) => { if (current) setRows(value.rows); }).catch(() => { if (current) setRows([]); });
    return () => { current = false; };
  }, [identity]);
  const values = rows.filter((row) => row.equity != null).map((row) => Number(row.equity));
  if (!values.length) return null;
  const low = Math.min(...values), high = Math.max(...values), span = high - low || 1;
  let previous = false;
  const path = rows.map((row, index) => {
    if (row.equity == null) { previous = false; return ""; }
    const segment = `${previous ? "L" : "M"}${20 + index * 760 / Math.max(1, rows.length - 1)},${180 - (Number(row.equity) - low) * 150 / span}`;
    previous = true;
    return segment;
  }).join(" ");
  return <div className="daily-equity">
    <div className="daily-equity-labels"><span>每日总资产</span><span>{low.toLocaleString("zh-CN", { maximumFractionDigits: 0 })} — {high.toLocaleString("zh-CN", { maximumFractionDigits: 0 })} 元</span></div>
    <svg viewBox="0 0 800 210" role="img" aria-label="按实际每日总资产绘制的资金曲线"><path d="M20 180H780" stroke="#d4dde3" fill="none" /><path d={path} stroke="#147d75" strokeWidth="2.5" fill="none" /></svg>
    <div className="daily-equity-labels"><span>{rows[0].date}</span><span>{rows.at(-1).date}</span></div>
  </div>;
}

export function DailyBacktests({initialRecord="",initialCompare=""} = {}) {
  const [info, setInfo] = useState(null), [runs, setRuns] = useState([]), [selected, setSelected] = useState(initialRecord);
  const [template, setTemplate] = useState("ma"), [definition, setDefinition] = useState("");
  const [start, setStart] = useState(""), [end, setEnd] = useState(""), [cash, setCash] = useState("10000000");
  const [profile, setProfile] = useState("historical"), [universe, setUniverse] = useState("sample"), [codes, setCodes] = useState("000001.SZ");
  const [question, setQuestion] = useState("这个策略在所选区间的收益和风险如何？"), [hypothesis, setHypothesis] = useState("");
  const [error, setError] = useState(""), [busy, setBusy] = useState(false);
  const [mode, setMode] = useState("strategy"), [compareId, setCompareId] = useState(initialCompare), [comparison, setComparison] = useState(null);
  const [runQuery, setRunQuery] = useState("");
  const timer = useRef(null), alive = useRef(true);
  async function refresh() {
    const value = await api("/daily-backtests");
    for(const id of new Set([initialRecord,initialCompare].filter(Boolean))){
      if(!value.runs.some(r=>r.id===id))value.runs.push(await api("/daily-backtests/"+encodeURIComponent(id)));
    }
    if (!alive.current) return;
    setInfo(value.info); setRuns(value.runs); setSelected((current) => current || value.runs[0]?.id || "");
    setStart((current) => current || (value.info.calendar.includes(value.info.defaults.start) ? value.info.defaults.start : value.info.calendar[0]) || "");
    setEnd((current) => current || (value.info.calendar.includes(value.info.defaults.end) ? value.info.defaults.end : value.info.calendar.at(-1)) || "");
    setDefinition((current) => current || JSON.stringify((value.info.templates.find(item => item.id === "ma") || value.info.templates[0]).definition, null, 2));
    clearTimeout(timer.current);
    if (value.runs.some(active)) timer.current = setTimeout(() => refresh().catch((reason) => setError(reason.message)), 1500);
  }
  useEffect(() => {
    alive.current = true;
    refresh().catch((reason) => setError(reason.message));
    return () => { alive.current = false; clearTimeout(timer.current); };
  }, []);
  useEffect(()=>{
    if(!initialCompare||!initialRecord)return;
    let live=true;
    api("/daily-comparison",{left:initialRecord,right:initialCompare})
      .then(x=>{if(live)setComparison(x);}).catch(e=>{if(live)setError(e.message);});
    return ()=>{live=false;};
  },[initialRecord,initialCompare]);
  function choose(value) {
    setTemplate(value);
    const item = info.templates.find((entry) => entry.id === value);
    if (item) setDefinition(JSON.stringify(item.definition, null, 2));
  }
  async function submit(event) {
    event.preventDefault(); setBusy(true); setError("");
    try {
      const body = { template: "custom", strategy: JSON.parse(definition), start, end, cash, profile, universe, codes, research: {question, hypothesis, seen_history: "历史探索，可能已看过本区间", selection_process: "用户手动配置；每次尝试单独保留"} };
      const run = await api("/daily-backtests", body);
      setSelected(run.id); await refresh();
    } catch (reason) { setError(reason instanceof SyntaxError ? "策略 JSON 格式有误，请检查括号、引号和逗号。" : reason.message); }
    finally { setBusy(false); }
  }
  async function stop(identity) {
    setError("");
    try { await api(`/daily-backtests/${identity}/cancel`, {}); await refresh(); }
    catch (reason) { setError(reason.message); }
  }
  let draft = null;
  try { draft = JSON.parse(definition); } catch (_) { /* JSON editor shows errors on submission. */ }
  function edit(section, key, value) {
    if (!draft) return;
    const next = structuredClone(draft);
    if (section) next[section][key] = value; else next[key] = value;
    if (next.kind === "python" && section === "entry" && Object.hasOwn(next.parameters || {}, key)) next.parameters[key] = value;
    setDefinition(JSON.stringify(next, null, 2));
  }
  function field(label, section, key, min = 0, step = "any") {
    return <label>{label}<input type="number" min={min} step={step} value={draft?.[section]?.[key] ?? ""} onChange={e => edit(section, key, ["window", "max_hold_days", "max_positions", "max_buy_securities"].includes(key) ? Number(e.target.value) : e.target.value)} /></label>;
  }
  const current = runs.find((run) => run.id === selected), running = runs.some(active);
  const covered=new Set(info?.known_codes||[]);
  const requested=universe==="sample"?(info?.sample_codes||[]):universe==="comparison"?(info?.comparison_codes||[]):universe==="all"?[...covered]:[...new Set(codes.toUpperCase().split(/[\s,，;；]+/).filter(Boolean))];
  const count=requested.filter(code=>covered.has(code)).length;
  const scopeOK=count>0 && count===requested.length;
  return <section className="daily-lab">
    <div className="daily-intro"><span className="daily-kicker">TUSHARE · 本地日线研究</span><h2>用实际数据，运行你的策略</h2><p>收盘生成信号，下一交易日开盘模拟成交。先检查本次所需数据，再运行策略并独立核对账目。策略和因子研究各自保存完整记录。</p></div>
    {error && <div className="daily-error" role="alert">{error}</div>}
    {!info ? <p role="status">正在读取本地数据范围…</p> : <>
      <div className="daily-data-summary">{info.ready ? <>行情日期 {info.calendar[0]} 至 {info.calendar.at(-1)} · {info.securities.toLocaleString()} 只证券记录；具体用途覆盖以本次检查为准。</> : "尚未找到已配置的数据目录，请检查本地安装说明。"}</div>
      <div className="daily-mode"><button type="button" className={mode === "strategy" ? "selected" : ""} onClick={() => setMode("strategy")}>策略回测</button><button type="button" className={mode === "factor" ? "selected" : ""} onClick={() => setMode("factor")}>独立因子研究</button></div>
      <div className={"daily-layout"+(initialRecord?" daily-record-first":"")}>
        {mode === "factor" ? <DailyFactorStudy info={info} running={running} onError={setError} onCreated={async run => { setSelected(run.id); await refresh(); }} /> :
        <form className="daily-card daily-form" onSubmit={submit}>
          <h3>本次回测</h3><details><summary>登记研究问题与假设</summary><label>研究问题<textarea value={question} onChange={e => setQuestion(e.target.value)} /></label><label>预期、对照和可能失败的情形<textarea value={hypothesis} onChange={e => setHypothesis(e.target.value)} /></label></details>
          <label>策略<select aria-label="策略" value={template} onChange={(event) => choose(event.target.value)}>{info.templates.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}<option value="custom">自定义 JSON</option></select></label>
          {draft && <label>策略名称<input aria-label="策略名称" value={draft.name || ""} onChange={event => edit(null, "name", event.target.value)} /></label>}
          <DailyStrategyLibrary definition={definition} onError={setError} onLoad={value => { setDefinition(JSON.stringify(value, null, 2)); setTemplate("custom"); }} />
          <div className="daily-two"><label>开始交易日<input aria-label="开始交易日" type="date" value={start} min={info.calendar[0]} max={info.calendar.at(-1)} onChange={(event) => setStart(event.target.value)} required /></label><label>结束交易日<input aria-label="结束交易日" type="date" value={end} min={info.calendar[0]} max={info.calendar.at(-1)} onChange={(event) => setEnd(event.target.value)} required /></label></div>
          <label>初始资金（元）<input aria-label="初始资金" type="number" min="1" step="0.01" value={cash} onChange={(event) => setCash(event.target.value)} required /></label>
          <label>股票范围<select aria-label="股票范围" value={universe} onChange={(event) => setUniverse(event.target.value)}><option value="sample">固定示例（覆盖 {info.sample_codes.length} 只）</option><option value="comparison">固定对照池（覆盖 {info.comparison_covered.length} / {info.comparison_codes.length} 只）</option><option value="custom">输入股票代码</option><option value="all">数据中的全部股票（{info.securities} 只）</option></select></label>
          <p className="daily-help">当前覆盖 {count} / {requested.length} 只。{scopeOK?"提交后将核对逐日资格与原始证据。":"请选择数据中的全部股票或输入已有的股票代码。"}</p>
          {universe === "custom" && <label>股票代码<textarea aria-label="股票代码" rows={3} value={codes} onChange={(event) => setCodes(event.target.value)} placeholder="例如：000001.SZ, 600000.SH" /></label>}
          <p className="daily-help">示例数据在 2018 年 5 至 9 月已核对；更换策略后仍会重新检查所需字段。固定对照股票池用于平台比较，全部股票选项会扩大范围。</p>
          <label>费用与分红口径<select aria-label="费用与分红口径" value={profile} onChange={(event) => setProfile(event.target.value)}><option value="jq">聚宽对照口径</option><option value="historical">历史费用口径</option></select></label>
          <p className="daily-help">{profile === "jq" ? "佣金万一，最低5元；滑点0.075%；卖出印花税万五，不计过户费。现金分红固定扣20%，除权日可用。买入按100股递增，科创最低200股。" : "印花税、过户费和交易单位按数据中的历史记录；佣金和滑点取策略设置。现金分红按税前金额，使用资料提供的到账日和股份上市日。单日模拟成交不超过全天成交量的5%；这只是日线容量假设。"}</p>
          {draft && template !== "custom" && <>
            {draft.kind !== "bbi_pullback" && <div className="daily-two">{field("历史窗口（交易日）", "entry", "window", 2, "1")}{field("信号阈值（0.05 = 5%）", "entry", "threshold", -1)}</div>}
            <div className="daily-two">{field("每只目标比例（0.2 = 20%）", "portfolio", "target_weight", .001)}{field("单股比例上限", "portfolio", "max_single_weight", .001)}</div>
            <div className="daily-two">{field("最多持仓股票数", "portfolio", "max_positions", 1, "1")}{field("每天最多买入股票数", "portfolio", "max_buy_securities", 1, "1")}</div>
            {field("最长持有交易日", "exit", "max_hold_days", 1, "1")}
            <div className="daily-two">{field("佣金比例", "execution", "commission_rate")}{field("最低佣金（元）", "execution", "minimum_commission")}</div>
            {field("滑点（基点，10 = 0.1%）", "execution", "slippage_bps")}
            {draft.kind === "python" && <><label>导入 Python 策略<input type="file" accept=".py" onChange={async e => { if (e.target.files[0]) edit(null, "source", await e.target.files[0].text()); }} /></label><label>Python 源码<textarea className="daily-json" rows={16} value={draft.source} onChange={e => edit(null, "source", e.target.value)} /></label><p className="daily-help">evaluate 接收截至当前日的行情、参数和状态；返回候选或退出提议。可在完整 JSON 中设置参数。仅运行你信任的代码。</p></>}
          </>}
          {draft && template !== "custom" && <DailyFactorLayers layers={draft.factor_layers} onChange={layers => edit(null, "factor_layers", layers)} />}
          {template === "custom" ? <label>完整策略 JSON<textarea className="daily-json" aria-label="完整策略 JSON" value={definition} onChange={(event) => setDefinition(event.target.value)} rows={16} spellCheck="false" /></label> : <button className="daily-text-button" type="button" onClick={() => setTemplate("custom")}>完整规则与因子叠加（JSON）</button>}
          <DailyRulePreview definition={draft} profile={profile} />
          <button className="daily-primary" type="submit" disabled={busy || running || !info.ready || !scopeOK}>{busy ? "正在提交…" : running ? "已有回测运行中" : "开始回测"}</button>
        </form>}
        <div className="daily-results">
          <div className="daily-card"><div className="daily-card-heading"><h3>运行记录</h3><button type="button" className="daily-text-button" onClick={() => refresh().catch((reason) => setError(reason.message))}>刷新</button></div>
            <label>查找研究记录<input value={runQuery} onChange={event => setRunQuery(event.target.value)} placeholder="策略名称、日期、研究问题或编号" /></label>
            {!runs.length ? <p className="daily-help">提交后，这里会显示进度和每次独立保存的结果。</p> : <div className="daily-runs">{runs.filter(run => [run.name, run.id, run.start, run.end, run.research?.question, labels[run.status]].some(value => String(value || "").toLowerCase().includes(runQuery.toLowerCase()))).map((run) => <button type="button" key={run.id} className={`daily-run ${selected === run.id ? "selected" : ""}`} onClick={() => { setSelected(run.id); setCompareId(""); setComparison(null); }}><span><b>{run.name}</b><small>{run.start} — {run.end} · {run.securities} 只</small></span><span className={`daily-run-status ${run.status}`}>{labels[run.status] || run.status}</span></button>)}</div>}
          </div>
          {current && <div className="daily-card"><div className="daily-card-heading"><h3>{current.name}</h3><span>{labels[current.status]}</span></div>
            <p className="daily-help">{current.kind === "factor" ? "独立统计研究 · 不创建交易账户" : `${current.profile === "jq" ? "聚宽对照口径" : "历史费用、税前分红"} · 模拟账户 · 初始资金 ${Number(current.cash).toLocaleString()} 元`}</p>
            {active(current) && <><p role="status">{current.progress ? `已完成 ${current.progress.sessions} / ${current.progress.total_sessions} 个交易日，运行至 ${current.progress.last_date}` : current.kind === "factor" ? `正在计算因子：${Math.round((current.factor_progress || 0) * 100)}%` : `${current.phase}…`}</p><progress aria-label="回测进度" max={current.total_sessions} value={current.progress?.sessions || 0} /><button type="button" className="daily-text-button" onClick={() => stop(current.id)} disabled={current.status === "cancelling"}>停止本次运行</button></>}
            {current.quality && <details open={!current.quality.passed}><summary>数据检查：{current.quality.passed ? "已通过" : `${current.quality.blocking_units} 项待解决`}</summary>{current.quality.findings.slice(0, 20).map((item, i) => <div key={i}><p><b>{item.kind}</b> · {item.count}</p><p>{item.impact}</p><p>{item.action}</p><pre>{JSON.stringify(item.samples, null, 2)}</pre></div>)}{current.quality.findings.length > 20 && <p>此处显示前 20 类；下载数据检查报告可查看全部 {current.quality.findings.length} 类。</p>}</details>}
            {current.verification && <p className="daily-help">独立核账：{current.verification.passed ? "通过" : "未通过"} · {current.verification.checks.length} 类检查</p>}
            {current.factor_result && <FactorResult result={current.factor_result} />}
            {current.kind === "factor" && current.downloads && <><DailyFactorTrace run={current} /><div className="daily-downloads">{current.downloads.map(name => <a key={name} href={`/api/v1/daily-backtests/${current.id}/files/${name}`} download>{name}</a>)}</div></>}
            <ResearchReportDownload key={current.id} source="daily" identity={current.id} title={current.name} status={current.status} />
            {current.status === "blocked" && current.downloads && <div className="daily-downloads">{current.downloads.map(name => <a key={name} href={`/api/v1/daily-backtests/${current.id}/files/${name}`} download>下载数据缺口明细</a>)}</div>}
            {current.metrics && <><div className="daily-metrics"><div><span>累计收益</span><b>{percent(current.metrics.total_return)}</b></div><div><span>最大回撤</span><b>{percent(current.metrics.max_drawdown)}</b></div><div><span>盈利持仓占比</span><b>{percent(current.metrics.win_rate)}</b></div></div><p className="daily-help">已结束持仓 {current.metrics.closed_positions ?? 0} 笔，盈利 {current.metrics.winning_positions ?? 0} 笔。盈亏计入买卖费用及对应分红、送转；期末未卖完的持仓不计入此比例。</p><EquityCurve identity={current.id} /><DailyRunDetails run={current} calendar={info.calendar} onError={setError} />
              <details><summary>风险、成本和连续账户分段</summary><table className="daily-table"><tbody>{[["年化收益", percent(current.metrics.cagr)], ["夏普", current.metrics.sharpe?.toFixed(3)], ["卡玛", current.metrics.calmar?.toFixed(3)], ["平均盈利 / 平均亏损", current.metrics.payoff_ratio?.toFixed(3)], ["平均持有交易日", current.metrics.average_holding_sessions?.toFixed(1)], ["年化双边换手", current.metrics.annual_two_way_turnover?.toFixed(3)], ["交易费用（元）", current.metrics.total_transaction_fees]].map(([name, value]) => <tr key={name}><th>{name}</th><td>{value ?? "不适用"}</td></tr>)}</tbody></table><table className="daily-table"><tbody>{current.metrics.annual?.map(row => <tr key={row.year}><th>{row.year}</th><td>{percent(row.total_return)}</td><td>回撤 {percent(row.max_drawdown)}</td></tr>)}</tbody></table><table className="daily-table"><thead><tr><th>比较基准</th><th>区间收益</th><th>策略超额</th></tr></thead><tbody>{current.metrics.benchmark_comparisons?.map(row => <tr key={`${row.series_id}-${row.kind}-${row.version}`}><th>{row.title}</th><td>{row.status === "known" ? percent(Number(row.net_return)) : "资料未齐"}</td><td>{row.excess_return == null ? "不适用" : percent(Number(row.excess_return))}</td></tr>)}</tbody></table><p className="daily-help">{current.metrics.benchmark_definition} {current.metrics.benchmark_gaps?.join("；")}</p></details>
              <details open={initialCompare?true:undefined}><summary>与另一记录比较</summary><select value={compareId} onChange={async e => { const id = e.target.value; setCompareId(id); setComparison(null); if (id) { try { setComparison(await api("/daily-comparison", { left: current.id, right: id })); } catch (reason) { setError(reason.message); } } }}><option value="">选择已完成记录</option>{runs.filter(run => run.metrics && run.id !== current.id).map(run => <option value={run.id} key={run.id}>{run.name} · {run.start} 至 {run.end}</option>)}</select>{comparison && <><p className="daily-help">{comparison.interpretation} 策略变化字段：{comparison.strategy_changes.join("、") || "无"}</p><table className="daily-table"><thead><tr><th>指标</th><th>本次</th><th>对照</th><th>对照 − 本次</th></tr></thead><tbody>{Object.entries(comparison.metrics).map(([key, value]) => <tr key={key}><th>{{total_return:"累计收益",max_drawdown:"最大回撤",sharpe:"夏普",win_rate:"胜率",closed_positions:"已平仓",total_transaction_fees:"费用"}[key]}</th><td>{value.left ?? "不适用"}</td><td>{value.right ?? "不适用"}</td><td>{value.right_minus_left?.toFixed(4) ?? "不适用"}</td></tr>)}</tbody></table><pre>{JSON.stringify(comparison.first_trade_difference, null, 2)}</pre></>}</details><div className="daily-downloads">{current.downloads.map((filename) => <a key={filename} href={`/api/v1/daily-backtests/${current.id}/files/${filename}`} download>{files[filename] || filename}</a>)}</div><details><summary>结果保存位置</summary><code>{current.result_path}</code></details></>}
            {!active(current) && !current.metrics && <p>{current.message}</p>}
            {current.can_resume && <p><button type="button" disabled={running} onClick={async () => {try {const run = await api(`/daily-backtests/${current.id}/resume`, {});setSelected(run.id);await refresh();} catch(reason) {setError(reason.message);}}}>从保存点继续运行</button><span className="daily-help">{current.saved_progress?.date ? ` 已保存至 ${current.saved_progress.date}，共 ${current.saved_progress.sessions} 个交易日。` : " 保留已完成的日期。"}</span></p>}
            {!active(current) && <><button type="button" className="daily-text-button" disabled={running} onClick={async () => {try {const run = await api(`/daily-backtests/${current.id}/retry`, {});setSelected(run.id);await refresh();} catch(reason) {setError(reason.message);}}}>按原设置重新运行（保留本次记录）</button><ResearchConclusion run={current} onError={setError} /></>}
            {current.error_detail && <details><summary>查看运行信息</summary><pre>{current.error_detail}</pre></details>}
          </div>}
        </div>
      </div>
    </>}
  </section>;
}
