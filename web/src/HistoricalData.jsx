import React, { useState } from "react";
import { api } from "./api.js";

const categoryNames = {
  calendar: "交易日历", prices: "未复权行情", volume_units: "成交量与单位", benchmark: "比较基准",
  identity: "历史身份", suspensions: "停复牌", risk_state: "风险状态", price_limits: "涨跌停",
  corporate_actions: "公司行为", cross_source: "两渠道核对",
};

export function HistoricalData({ state, busy, enqueue, ui }) {
  const { Panel, Field, Button, Help, Detail, Table } = ui;
  const [path, setPath] = useState("");
  const [versionId, setVersionId] = useState("");
  const [query, setQuery] = useState("");
  const [results, setResults] = useState([]);
  const [selected, setSelected] = useState("");
  const [start, setStart] = useState("2012-01-01");
  const [end, setEnd] = useState("");
  const [report, setReport] = useState(null);
  const [error, setError] = useState("");
  const [reading, setReading] = useState(false);
  const version = state.historical_data?.find((item) => item.id === versionId) || state.historical_data?.[0];
  const metadata = version?.manifest?.metadata;
  const finalDate = end || metadata?.data_end || "";
  const read = async (url, update) => {
    setReading(true); setError("");
    try { update(await api(url)); } catch (failure) { setError(failure.message); }
    finally { setReading(false); }
  };
  return <Panel title="历史范围与资料资格 · 第1期">
    <Help>这里保留退市证券、旧代码和日期不明的记录。资料取得、字段检查和账户资格分别记录；新资料不会自动成为可回测快照。</Help>
    <div className="form-grid">
      <Field label="历史资料版本目录"><input value={path} onChange={(event) => setPath(event.target.value)} placeholder="选择本机已生成的版本目录" /></Field>
      <Button disabled={busy || !path.trim()} onClick={() => enqueue("/data/historical-versions", { path: path.trim() })}>导入资料版本</Button>
    </div>
    {version && <>
      <Field label="本次使用的固定版本"><select value={version.id} onChange={(event) => { setVersionId(event.target.value); setSelected(""); setResults([]); setReport(null); setEnd(""); }}>
        {state.historical_data.map((item) => <option key={item.id} value={item.id}>{item.manifest.metadata.data_end} · {item.version_id.slice(0, 12)}</option>)}
      </select></Field>
      <p>保留 {metadata.raw_original_provider_codes} 条原始代码记录、{metadata.candidate_identity_groups} 个候选身份组；资料截至 {metadata.data_end}。完整历史范围仍未证明，账户资格未授予。</p>
      <Table rows={metadata.years.filter((row) => row.year >= 2012)} columns={[
        { key: "year", label: "年份" }, { key: "candidate_provider_codes", label: "候选代码" },
        { key: "calendar_unknown_candidates", label: "日历分母未知" },
        { key: "daily_missing_unexplained", label: "无价原因待核日数" },
        { key: "price_suspension_conflicts", label: "有价与停牌冲突日数" },
      ]} />
      <div className="form-grid">
        <Field label="查询历史代码"><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="例如 300001 或 000787" /></Field>
        <Button disabled={busy || reading} onClick={() => read(`/data/historical-versions/${encodeURIComponent(version.id)}/securities?query=${encodeURIComponent(query)}`, (value) => { setResults(value.records); setSelected(""); })}>查找保留的历史身份</Button>
        <Field label="证券身份"><select value={selected} onChange={(event) => setSelected(event.target.value)}>
          <option value="">请选择查询结果</option>
          {results.map((item) => <option key={item.provider_code} value={item.security_id}>{item.provider_code} · {item.display_name_for_reference_only}（名称仅供辨认）</option>)}
        </select></Field>
        <Field label="检查起点"><input type="date" value={start} onChange={(event) => setStart(event.target.value)} /></Field>
        <Field label="检查终点"><input type="date" value={finalDate} onChange={(event) => setEnd(event.target.value)} /></Field>
      </div>
      <div className="form-footer">
        <Button disabled={busy || !selected || !start || !finalDate} onClick={() => enqueue(`/data/historical-versions/${encodeURIComponent(version.id)}/assess`, { security_ids: [selected], start, end: finalDate, purpose: "data_inspection" })}>读取并检查分项资料</Button>
        <Button kind="secondary" disabled={busy || !selected || !start || !finalDate} onClick={() => enqueue(`/data/historical-versions/${encodeURIComponent(version.id)}/assess`, { security_ids: [selected], start, end: finalDate, purpose: "account" })}>核查账户准入</Button>
      </div>
    </>}
    {(state.historical_assessments || []).map((item) => <p key={item.id}><Button kind="secondary" disabled={reading} onClick={() => read(`/data/historical-assessments/${encodeURIComponent(item.id)}`, setReport)}>{item.selection.join("、")} · {item.requested_start} 至 {item.requested_end} · {item.purpose === "account" ? "账户仍阻断" : "查看资料核验"}</Button></p>)}
    {(state.historical_compilations || []).map((item) => <div key={item.id}>
      <p>{item.selection?.join("、")}：已读取 {item.requested_start} 至 {item.requested_end} 的输入包，仍有资料缺失或冲突，未生成可回测快照。</p>
      <Detail title="查看此次读取的具体阻断记录" value={item} />
    </div>)}
    {report && <>
      <Table rows={report.categories || []} columns={[
        { key: "year", label: "年份" }, { key: "category", label: "类别", render: (value) => categoryNames[value] || value },
        { key: "originals_obtained", label: "已有相关原件", render: (value) => value ? "已取得部分或整段，覆盖见记录" : "尚缺" },
        { key: "field_checks_passed", label: "字段检查", render: (value) => value ? "本项通过" : "仍待核" },
        { key: "account_qualified", label: "账户资格", render: () => "未授予" },
      ]} />
      <Detail title="日期范围、来源边界和具体阻断记录" value={report} />
    </>}
    {error && <p role="alert">{error}</p>}
  </Panel>;
}
