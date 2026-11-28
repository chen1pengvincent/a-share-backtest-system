import React, { useState } from "react";
import { api } from "./api.js";

export function DailyFactorStudy({ info, running, onCreated, onError }) {
  const [kind, setKind] = useState("momentum"), [window, setWindow] = useState(20);
  const [start, setStart] = useState("2018-05-02"), [end, setEnd] = useState("2018-05-31");
  const [horizon, setHorizon] = useState(5), [groups, setGroups] = useState(5);
  const [scope, setScope] = useState("declared_full_shsz"), [codes, setCodes] = useState("");
  const [hypothesis, setHypothesis] = useState("过去20日涨幅较高的股票，之后5个交易日的收益排名是否更高？");
  const [train, setTrain] = useState(""), [validation, setValidation] = useState("");
  const [source, setSource] = useState('def evaluate(context, parameters, state):\n    values = {}\n    for sid in context["securities"]:\n        row = context["current"].get(sid)\n        value = row.get("close") if row else None\n        values[sid] = {"status": "known" if value is not None else "missing", "value": value, "reason": None if value is not None else "没有收盘价"}\n    return {"factors": values}\n');
  const [busy, setBusy] = useState(false);
  async function submit(event) {
    event.preventDefault(); setBusy(true);
    try {
      const factor = { name: `${kind} ${window}日`, kind, window: Number(window), price_basis: "adjusted" };
      if (kind === "python") factor.source = source;
      const study = { question: "因子与后续收益的关系", hypothesis, control: "同日股票间的排名与分组比较", seen_history: "本次属于探索，历史可能已被查看", selection_process: "手动登记参数，不自动选择赢家", conclusion_policy: "保留负面结果；覆盖与不确定性分别判断", start_date: start, end_date: end, scope, groups: Number(groups), label: { horizon: Number(horizon), as_of: info.calendar.at(-1), definition: "next_open_adjusted_close" } };
      if (train || validation) study.split = { train_end: train, validation_start: validation };
      const run = await api("/daily-factor-studies", { factor, study, codes });
      await onCreated(run);
    } catch (reason) { onError(reason.message); }
    finally { setBusy(false); }
  }
  return <form className="daily-card daily-form" onSubmit={submit}>
    <h3>独立因子研究</h3><p className="daily-help">研究因子排名与后续涨跌的关系。包含历史沪深股票和 ST 股票；上市资格按当日判断。分组差是统计指标。</p>
    <label>因子<select value={kind} onChange={e => setKind(e.target.value)}><option value="momentum">过去一段时间的涨幅</option><option value="ma_gap">价格相对均线的偏离</option><option value="volatility">波动率</option><option value="python">Python 因子</option></select></label>
    <div className="daily-two"><label>历史窗口<input type="number" min="1" max="10000" value={window} onChange={e => setWindow(e.target.value)} required /></label><label>后续收益观察天数<input type="number" min="1" max="252" value={horizon} onChange={e => setHorizon(e.target.value)} required /></label></div>
    <div className="daily-two"><label>研究开始<input type="date" value={start} onChange={e => setStart(e.target.value)} required /></label><label>研究结束<input type="date" value={end} onChange={e => setEnd(e.target.value)} required /></label></div>
    <label>股票范围<select value={scope} onChange={e => setScope(e.target.value)}><option value="declared_full_shsz">声明的沪深全市场（逐项报告覆盖）</option><option value="declared_subset">指定股票</option></select></label>
    {scope === "declared_subset" && <label>股票代码<textarea value={codes} onChange={e => setCodes(e.target.value)} placeholder="000001.SZ, 600000.SH" required /></label>}
    <label>分组数<input type="number" min="2" max="20" value={groups} onChange={e => setGroups(e.target.value)} required /></label>
    <label>要验证的想法<textarea value={hypothesis} onChange={e => setHypothesis(e.target.value)} required /></label>
    <details><summary>按时间分段（可选）</summary><div className="daily-two"><label>探索段结束<input type="date" value={train} onChange={e => setTrain(e.target.value)} /></label><label>比较段开始<input type="date" value={validation} onChange={e => setValidation(e.target.value)} /></label></div><p className="daily-help">跨越比较段起点的未来收益标签从探索段剔除；这些历史结果不标成未见样本。</p></details>
    {kind === "python" && <><label>导入 .py 文件<input type="file" accept=".py" onChange={async e => { if (e.target.files[0]) setSource(await e.target.files[0].text()); }} /></label><label>Python 因子源码<textarea className="daily-json" rows={15} value={source} onChange={e => setSource(e.target.value)} /></label></>}
    <p className="daily-help">标签使用次日未复权开盘价至第 N 个交易日收盘价，并按复权因子处理其间权益变化；停牌或缺价保留缺失状态。</p>
    <button className="daily-primary" disabled={busy || running || !info.ready}>{busy ? "正在提交…" : running ? "已有研究运行中" : "开始因子研究"}</button>
  </form>;
}

export function FactorResult({ result }) {
  const daily = result.diagnostics.daily;
  return <><p>{result.status === "completed" ? "声明范围已计算完整" : "已完成现有资料的计算，覆盖仍有缺口"}</p>
    <div className="daily-metrics"><div><span>股票 × 日期样本</span><b>{result.row_count.toLocaleString()}</b></div><div><span>平均排名相关性</span><b>{result.diagnostics.mean_rank_ic?.toFixed(4) ?? "不适用"}</b></div><div><span>可计算日期</span><b>{result.diagnostics.valid_ic_dates}</b></div></div>
    <p className="daily-help">排名相关性越接近 1，因子排序与后续收益排序越一致；接近 −1 则相反。分组差没有扣除交易成本。</p>
    <p className="daily-help">应纳 {result.coverage.expected.toLocaleString()}，字段齐全 {result.coverage.covered.toLocaleString()}。{result.scope_evidence_missing ? "全市场历史成员证明尚不完整。" : ""}所有缺失样本保留在下载文件中。</p>
    <details><summary>逐日诊断与分组差</summary><table className="daily-table"><thead><tr><th>日期</th><th>有效样本</th><th>排名相关性</th><th>最高组 − 最低组</th></tr></thead><tbody>{daily.map(row => <tr key={row.date}><td>{row.date}</td><td>{row.valid_samples}</td><td>{row.rank_ic?.toFixed(4) ?? "不适用"}</td><td>{row.high_minus_low == null ? "不适用" : `${(row.high_minus_low * 100).toFixed(2)}%`}</td></tr>)}</tbody></table></details>
    {result.label_split && <details><summary>时间分段</summary><pre>{JSON.stringify(result.label_split, null, 2)}</pre></details>}
  </>;
}
