import React, { useEffect, useState } from "react";
import { api, downloadJSON } from "./api.js";

const pct = value => value == null ? "未设置" : `${(Number(value) * 100).toFixed(2)}%`;
const uses = { display: "仅展示", rank: "排序", filter: "筛选", position: "仓位", exit: "退出" };

export function DailyRulePreview({ definition, profile }) {
  if (!definition) return <p className="daily-help">填写有效 JSON 后可预览规则。</p>;
  const entry = definition.entry || {}, portfolio = definition.portfolio || {}, exit = definition.exit || {};
  const kind = { momentum: "动量", price_above_ma: "均线偏离", bbi_pullback: "BBI 回踩", python: "Python" }[definition.kind] || definition.kind;
  return <details><summary>本次规则预览</summary>
    <p>{definition.name} · {kind} · {definition.price_basis === "adjusted" ? "复权价格" : "原始价格"}。</p>
    <p>历史窗口 {entry.window ?? "未设置"} 根有效日线；{definition.kind === "bbi_pullback" ? `J 值阈值 ${entry.j_threshold}` : definition.kind === "python" ? "具体信号由下方源码和参数定义" : `信号阈值 ${entry.threshold}`}。</p>
    <p>每只目标 {pct(portfolio.target_weight)}，单股上限 {pct(portfolio.max_single_weight)}；最多持有 {portfolio.max_positions ?? "未设置"} 只，每天最多新买 {portfolio.max_buy_securities ?? "未设置"} 只。</p>
    <p>{exit.max_hold_days == null ? "未设最长持有期" : `最长持有 ${exit.max_hold_days} 个交易日`}；{exit.trend_exit ? "启用趋势退出" : "未启用趋势退出"}，{exit.risk_exit ? "启用风险状态退出" : "未启用风险状态退出"}。</p>
    <p>收盘生成信号，下一交易日开盘执行。结束日用于最后一次执行和估值；如需观察某日信号，请将结束日设在其后至少一个交易日。</p>
    <p>{profile === "jq" ? "本次使用聚宽对照费用与分红口径，会覆盖策略中的费用设置。" : "本次采用历史费用、税前分红，佣金与滑点使用当前策略设置。"}</p>
    {(definition.factor_layers || []).map((layer, index) => <p key={index}>因子 {index + 1}：{layer.factor?.name || layer.factor?.kind} → {(layer.uses || []).map(use => uses[use] || use).join("、")}。</p>)}
    <details><summary>完整条件、退出和因子定义</summary><pre>{JSON.stringify(definition, null, 2)}</pre></details>
    <p className="daily-help">预览依据当前填写的定义。保存版本和开始运行时，程序会检查规则是否完整。</p>
  </details>;
}

export function DailyStrategyLibrary({ definition, onLoad, onError }) {
  const [records, setRecords] = useState([]), [drafts, setDrafts] = useState([]), [query, setQuery] = useState("");
  const [reason, setReason] = useState(""), [notice, setNotice] = useState(""), [busy, setBusy] = useState(false);
  useEffect(() => { setNotice(""); }, [definition]);
  async function refresh() {
    const value = await api("/v04/state");
    setRecords(value.strategies || []); setDrafts(value.strategy_drafts || []);
  }
  async function save(incomplete = false) {
    setBusy(true); setNotice("");
    try {
      const parsed = JSON.parse(definition);
      const saved = await api(`/v04/strategies${incomplete ? "/drafts" : ""}`, { definition: parsed, ...(incomplete ? { reason } : {}) });
      await refresh();
      setNotice(incomplete ? "草稿已保存，补全后可校验为可运行版本。" : `版本已保存：${saved.version.slice(0, 12)}。旧版本保留。`);
    } catch (error) { onError(error instanceof SyntaxError ? "策略 JSON 格式有误，请先检查。" : error.message); }
    finally { setBusy(false); }
  }
  const filtered = records.filter(row => [row.name, row.version, row.definition?.kind].some(value => String(value || "").toLowerCase().includes(query.toLowerCase())));
  return <details onToggle={event => { if (event.target === event.currentTarget && event.currentTarget.open) refresh().catch(error => onError(error.message)); }}>
    <summary>保存、导入与查找策略版本</summary>
    <div className="daily-library-actions"><button type="button" disabled={busy} onClick={() => save()}>校验并保存当前版本</button><button type="button" onClick={() => { try { downloadJSON("策略定义.json", JSON.parse(definition)); } catch { onError("请先修正策略 JSON 格式。"); } }}>导出定义</button></div>
    <label>导入策略 JSON<input type="file" accept=".json" onChange={async event => { const file = event.target.files?.[0]; if (!file) return; try { const value = JSON.parse(await file.text()); if (!value || Array.isArray(value) || typeof value !== "object") throw new Error(); onLoad(value.definition || value); } catch { onError("文件需要包含一个策略定义对象。"); } event.target.value = ""; }} /></label>
    {notice && <p role="status">{notice}</p>}
    <label>查找名称、类型或版本<input value={query} onChange={event => setQuery(event.target.value)} /></label>
    <div className="daily-library-list">{filtered.map(row => <button key={row.id} type="button" onClick={() => onLoad(row.definition)}><b>{row.name}</b><small>{row.version.slice(0, 12)} · {row.created_at?.slice(0, 10)}</small></button>)}</div>
    {!filtered.length && <p className="daily-help">暂无匹配版本。保存后可随时载入并继续编辑。</p>}
    <details><summary>未完成草稿（{drafts.length}）</summary>
      <label>还需要补充什么<textarea rows={2} value={reason} onChange={event => setReason(event.target.value)} /></label>
      <button type="button" disabled={busy || !reason.trim()} onClick={() => save(true)}>保存为草稿</button>
      {drafts.map(row => <p key={row.id}><button type="button" className="daily-text-button" onClick={() => { onLoad(row.definition); setReason(row.reason); }}>{row.definition?.name || "未命名草稿"}：{row.reason}</button></p>)}
    </details>
  </details>;
}
