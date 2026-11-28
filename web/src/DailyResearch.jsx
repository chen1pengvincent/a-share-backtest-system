import React, { useState } from "react";
import { api } from "./api.js";
import { dailyBaselineSpec } from "./daily-research.js";

export function DailyDataPanel({ state, busy, enqueue, ui }) {
  const { Panel, Field, Button, Help, Detail, DetailBrowser } = ui;
  const [collectionId, setCollectionId] = useState(state.data_collections?.[0]?.id || "");
  const [path, setPath] = useState("");
  const [report, setReport] = useState(null);
  const [error, setError] = useState("");
  const [format, setFormat] = useState("multiyear");
  const [coverageId, setCoverageId] = useState("");
  const coverage = state.scope_coverage?.find((item) => item.id === coverageId) || state.scope_coverage?.[0];
  return <Panel title="Tushare＋AKShare 日频研究资料">
    <Help>按冻结计划核对日期、历史证券身份、实际权益和当时规则。Tushare为主，AKShare补充；缺少补充会披露，已有实质冲突会阻断相关结果。每份资料只支持核验报告列出的范围。</Help>
    <form onSubmit={(event) => { event.preventDefault(); enqueue("/data/daily-research", { ...(format === "legacy" ? { collection_id: collectionId } : {}), path }); }}>
      <div className="form-grid">
        <Field label="资料格式"><select value={format} onChange={(e) => setFormat(e.target.value)}><option value="multiyear">多年研究资料包（已含主源原件）</option><option value="legacy">2025年既有回归资料</option></select></Field>
        {format === "legacy" && <Field label="已有Tushare原始版本"><select required value={collectionId} onChange={(e) => setCollectionId(e.target.value)}>
          <option value="">选择原始数据</option>{state.data_collections.map((item) => <option key={item.id} value={item.id}>{item.config?.start_date} 至 {item.config?.end_date} · {item.id.slice(-12)}</option>)}
        </select></Field>}
        <Field label="冻结资料目录"><input required value={path} onChange={(e) => setPath(e.target.value)} placeholder="输入交付资料文件夹的完整路径" /></Field>
      </div>
      <Button type="submit" disabled={busy || !path || (format === "legacy" && !collectionId)}>核对并生成日频研究数据</Button>
    </form>
    <p>这个操作读取已保存原件，不额外联网下载。每次新回测还会重核原件、转换结果和快照身份。</p>
    {(state.daily_quality || []).map((item) => <p key={item.id}><Button kind="text" onClick={async () => { try { setError(""); setReport(await api(`/data/daily-quality/${item.id}`)); } catch (e) { setError(e.message); } }}>查看数据核对报告 · {item.id.slice(-12)}</Button></p>)}
    {error && <Help danger>{error}</Help>}
    {report && <Detail title="双方原值、差异、采用规则与限制" value={report} />}
    {coverage && <section>
      <h3>历史范围与覆盖</h3>
      <Help>逐年展示已登记的沪深北历史范围，包括退市证券及尚未解决的问题。取得原始数据不等于已获准回测；可以运行的范围仍以核对通过的数据版本为准。</Help>
      <Field label="覆盖报告版本"><select value={coverage.id} onChange={(e) => setCoverageId(e.target.value)}>
        {state.scope_coverage.map((item) => <option key={item.id} value={item.id}>{item.title} · {item.created_at?.slice(0, 10)}</option>)}
      </select></Field>
      <Detail title="已覆盖项目与整体缺口" value={coverage.summary} />
      {DetailBrowser && <DetailBrowser result={coverage} />}
    </section>}
  </Panel>;
}

export function DailyStrategyEditor({ state, busy, post, ui }) {
  const { Panel, Field, Button, Help } = ui;
  const snapshots = state.snapshots.filter((item) => item.evidence === "research_model");
  const [snapshotId, setSnapshotId] = useState("");
  const snapshot = snapshots.find((item) => item.id === snapshotId) || snapshots[0];
  const [name, setName] = useState("20日均线研究");
  const [kind, setKind] = useState("moving_average");
  const [lookback, setLookback] = useState(20);
  const [weight, setWeight] = useState("0.95");
  if (!snapshot) return null;
  const plan = snapshot.daily_research.plan;
  const maxLookback = plan.dates.max_lookback || 44;
  return <Panel title="配置已支持的日频研究策略">
    <Help>使用所选资料的完整证券集合，按历史上市区间参与。20日均线、总仓位95%沿用固定验收参数；修改参数保存为独立探索记录。多证券按相同比例分配目标仓位，按冻结顺序共用现金。</Help>
    <form onSubmit={async (event) => {
      event.preventDefault();
      const spec = dailyBaselineSpec(snapshot.daily_research);
      const priority = spec.strategy.priority;
      const each = String(Math.floor(Number(weight) * 100000000 / priority.length) / 100000000);
      spec.strategy = { kind, price_basis: "raw", weights: Object.fromEntries(priority.map((sid) => [sid, each])), priority, ...(kind === "moving_average" ? { lookback: Number(lookback) } : {}) };
      const parent = state.strategies.find((item) => JSON.stringify(item.spec?.strategy) === JSON.stringify(plan.strategy));
      await post("/strategies", { name, description: "日频研究；价格型策略，参数变化作为探索记录。", spec, ...(parent ? { parent_id: parent.id } : {}) }, "已保存独立策略版本，请到回测页选择它。");
    }}>
      <div className="form-grid">
        <Field label="日期与证券范围"><select value={snapshot.id} onChange={(e) => setSnapshotId(e.target.value)}>{snapshots.map((item) => <option key={item.id} value={item.id}>{item.daily_research.plan.selection.current_label || `${item.daily_research.plan.selection.security_ids.length}个历史身份`} · {item.daily_research.plan.dates.evaluation_start} 至 {item.daily_research.plan.dates.evaluation_end} · {item.id.slice(-8)}</option>)}</select></Field>
        <Field label="研究策略名称"><input required value={name} onChange={(e) => setName(e.target.value)} /></Field>
        <Field label="策略规则"><select value={kind} onChange={(e) => setKind(e.target.value)}><option value="moving_average">收盘价高于均线时持有</option><option value="buy_hold">买入后持有</option></select></Field>
        {kind === "buy_hold" && <Help>此策略只在首次建仓时买入；之后才上市的证券不会自动补买。均线策略则在各证券取得足够历史数据后参与。</Help>}
        {kind === "moving_average" && <Field label="均线窗口（交易日）" hint={`此资料计划最多${maxLookback}日；实际历史不足时拒绝运行，后来上市证券先积累所需历史。`}><input type="number" min="2" max={maxLookback} step="1" required value={lookback} onChange={(e) => setLookback(e.target.value)} /></Field>}
        <Field label="总目标仓位比例" hint="0.95表示95%；按完整集合等额分配，不借款、不做空。"><input required type="number" min="0" max="1" step="0.01" value={weight} onChange={(e) => setWeight(e.target.value)} /></Field>
      </div>
      <Button type="submit" disabled={busy}>保存新研究策略</Button>
    </form>
  </Panel>;
}
