import React, { useEffect, useState } from "react";
import { api } from "./api.js";
import { DailyResearchChart } from "./DailyResearchChart.jsx";

const code = sid => sid?.match(/_(\d{6})_/)?.[1] || sid;
const statuses = {hit:"命中",not_hit:"未命中",excluded:"不符合股票池",missing:"缺资料",unknown:"无法判断",passed:"通过",not_required:"未使用"};
const number = value => value == null ? "—" : Number(value).toLocaleString("zh-CN", {maximumFractionDigits: 4});

export function DailyRunDetails({ run, calendar, onError }) {
  const [day, setDay] = useState(run.start), [trace, setTrace] = useState(null), [filter, setFilter] = useState("");
  const [page, setPage] = useState(0), [chosen, setChosen] = useState(null), [opened, setOpened] = useState(false);
  useEffect(() => { setDay(run.start); setTrace(null); setChosen(null); setPage(0); }, [run.id]);
  useEffect(() => {
    if (!opened) return;
    let current = true;
    setTrace(null); setPage(0);
    api(`/daily-backtests/${run.id}/trace?day=${day}`).then(value => { if(current) setTrace(value); }).catch(error => { if(current) onError(error.message); });
    return () => { current = false; };
  }, [run.id, day, opened]);
  const evaluation = trace?.decision?.evaluation;
  const rows = (evaluation?.universe_results || trace?.decision?.candidates || []).filter(row => !filter || String(code(row.security_id)).includes(filter) || row.reason?.includes(filter));
  const candidates = evaluation?.candidate_trace || trace?.decision?.candidates || [];
  const gate = evaluation?.macro;
  const unscanned = ["macro_disallow","waiting_macro"].includes(evaluation?.status);
  return <details onToggle={e => {if(e.target === e.currentTarget) setOpened(e.currentTarget.open);}}><summary>逐日追溯：命中、因子、计划和成交</summary>
    <div className="daily-two"><label>查看日期<select aria-label="追溯日期" value={day} onChange={e => setDay(e.target.value)}>{calendar.filter(date => date >= run.start && date <= run.end).map(date => <option key={date}>{date}</option>)}</select></label><label>筛选代码或原因<input value={filter} onChange={e => {setFilter(e.target.value);setPage(0);}} /></label></div>
    {!trace ? <p>正在读取当次保存的记录…</p> : <>
      {trace.closing_account.map(row => <p key={row.date}>收盘现金 {number(row.cash)} 元 · 持仓市值 {number(row.holdings_value)} 元 · 应收分红 {number(row.receivables)} 元</p>)}
      {!trace.decision ? <p>本日没有保存新的信号计划。区间最后一天只记账，不再生成区间外交易。</p> : <>
        {gate && <p>宏观时段　{gate.status==="allow"?"允许产生新机会":"本日停止新增风险"} · 信号日期 {gate.date} · 回顾时段版本 {gate.rule_version.slice(-8)}</p>}
        <p>{unscanned ? "本日未扫描新的选股机会；原持仓退出与待卖记录仍按原规则处理。" :
          "基础命中 "+(evaluation?.base_hits?.length ?? trace.decision.candidates.length)+" · 最终候选 "+trace.decision.candidates.length}
          {" · 冻结订单 "+trace.decision.plan.orders.length+" · 计划执行日 "+trace.planned_execution_date}</p>
        <div className="daily-table-scroll"><table className="daily-table"><thead><tr><th>股票</th><th>基础判断</th><th>原始分数</th><th>最终顺序</th><th>目标比例</th><th>原因</th></tr></thead><tbody>{rows.slice(page * 20, page * 20 + 20).map(row => {
          const candidate = candidates.find(x => x.security_id === row.security_id);
          const rank = trace.decision.candidates.findIndex(x => x.security_id === row.security_id);
          return <tr key={row.security_id}><td><button type="button" className="daily-text-button" onClick={() => setChosen(row.security_id)}>{code(row.security_id)}</button></td><td>{statuses[row.status] || row.status}</td><td>{number(row.base_score)}</td><td>{rank >= 0 ? rank + 1 : "—"}</td><td>{candidate ? `${(Number(candidate.target_weight) * 100).toFixed(2)}%` : "—"}</td><td>{candidate?.plan_exclusion || row.reason}</td></tr>;
        })}</tbody></table></div>
        <p>共 {rows.length} 条 <button type="button" disabled={!page} onClick={() => setPage(page - 1)}>上一页</button> {page + 1} / {Math.max(1, Math.ceil(rows.length / 20))} <button type="button" disabled={(page + 1) * 20 >= rows.length} onClick={() => setPage(page + 1)}>下一页</button></p>
        {chosen && <details open><summary>{code(chosen)} 的当次证据</summary><pre>{JSON.stringify({基础判断: rows.find(row => row.security_id === chosen), 因子各层: evaluation?.layer_results?.map(layer => ({用途:layer.uses,值:layer.all_base_values?.[chosen],处理:(layer.rows||[]).filter(row => row.security_id === chosen)})),冻结订单:trace.decision.plan.orders.filter(row => row.security_id === chosen),未入计划:trace.decision.plan.excluded.filter(row => row.security_id === chosen),退出判断:trace.decision.exit_checks.filter(row => row.security_id === chosen)}, null, 2)}</pre></details>}
      </>}
      <details><summary>本日开盘成交（{trace.opening_fills.length} 笔）</summary>
        <table className="daily-table"><thead><tr><th>股票</th><th>方向</th><th>股数</th><th>实际成交价</th></tr></thead><tbody>{trace.opening_fills.map((fill, i) => <tr key={fill.fill_id || i}><td><button type="button" className="daily-text-button" onClick={() => setChosen(fill.security_id)}>{code(fill.security_id)}</button></td><td>{fill.side === "sell" ? "卖出" : "买入"}</td><td>{number(fill.quantity)}</td><td>{number(fill.fill_price)}</td></tr>)}</tbody></table>
        <pre>{JSON.stringify(trace.opening_fills, null, 2)}</pre></details>
      <details><summary>本次计划的后续成交与未成交原因</summary>
        {trace.planned_volume_caps?.length>0 && <><p>成交量约束按实际执行日核对，可执行数量仍须满足交易单位。</p>
          <table className="daily-table"><thead><tr><th>证券</th><th>执行日</th><th>冻结股数</th><th>量能允许股数</th><th>因量能未成交股数</th></tr></thead><tbody>
          {trace.planned_volume_caps.map(c=><tr key={c.order_id}><td>{code(c.security_id)}</td><td>{c.date}</td><td>{number(c.quantity)}</td><td>{number(c.allowed)}</td><td>{number(c.deferred)}</td></tr>)}</tbody></table></>}
        {trace.planned_execution?.some(e=>e.outcomes?.length) ? <pre>{JSON.stringify(trace.planned_execution,null,2)}</pre> :
         !trace.planned_volume_caps?.length && <p>当次记录没有进一步的执行明细。</p>}</details>
      <p className="daily-help">此处读取回测当次保存的记录；完整范围可从“逐日决策证据”下载。</p>
    </>}
    {opened && chosen && <DailyResearchChart run={run} selected={chosen} onSelect={setChosen} focusDay={day}
      onDate={date => {if (calendar.includes(date) && date >= run.start && date <= run.end) setDay(date);}} />}
  </details>;
}

export function ResearchConclusion({ run, onError }) {
  const [text, setText] = useState(run.conclusion?.text || ""), [saved, setSaved] = useState(false);
  useEffect(() => {setText(run.conclusion?.text || "");setSaved(false);}, [run.id]);
  return <details><summary>研究问题与结论</summary>
    {run.research?.question && <p>问题：{run.research.question}</p>}
    {run.research?.hypothesis && <p>假设：{run.research.hypothesis}</p>}
    <p className="daily-help">记录对照、覆盖、不确定性与反例；无改善也是有效结论。本次历史已被查看，不能重新标为未见样本。</p>
    <label>我的结论<textarea rows={5} value={text} onChange={e => {setText(e.target.value);setSaved(false);}} /></label>
    <button type="button" onClick={async () => {try {await api(`/daily-backtests/${run.id}/conclusion`, {text});setSaved(true);} catch(error) {onError(error.message);}}}>{saved ? "已保存" : "保存结论"}</button>
  </details>;
}
