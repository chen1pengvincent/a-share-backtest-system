import React from "react";

const uses = {display: "仅展示", rank: "排序", filter: "二次筛选", position: "调整仓位", exit: "触发退出"};
const fresh = () => ({factor: {name: "20日动量", kind: "momentum", window: 20, price_basis: "adjusted"}, uses: ["display"], direction: "descending", filter: {operator: ">", threshold: "0"}, position: {intercept: "0.2", slope: "1", min: "0", max: "0.3", rebalance_existing: false}, exit: {operator: "<", threshold: "0", fraction: "1"}});

export function DailyFactorLayers({ layers, onChange }) {
  function update(index, area, key, value) {
    const next = structuredClone(layers);
    if (area) next[index][area][key] = value; else next[index][key] = value;
    onChange(next);
  }
  const numeric = (i, area, key, title) => <label>{title}<input type="number" step="any" value={layers[i][area]?.[key] ?? ""} onChange={e => update(i, area, key, e.target.value)} /></label>;
  return <details><summary>叠加因子：排序、筛选、仓位和退出</summary>
    <p className="daily-help">不添加时按基础策略运行。仅展示不改变交易；其他用途会形成新的有效策略版本。</p>
    {layers.map((layer, i) => <div className="daily-layer" key={i}>
      <label>第 {i + 1} 层因子<select value={layer.factor.kind} onChange={e => update(i, "factor", "kind", e.target.value)}><option value="momentum">涨幅</option><option value="ma_gap">均线偏离</option><option value="volatility">波动率</option>{!["momentum", "ma_gap", "volatility"].includes(layer.factor.kind) && <option value={layer.factor.kind}>{layer.factor.kind}（完整 JSON 编辑）</option>}</select></label>
      <label>窗口<input type="number" min="2" value={layer.factor.window} onChange={e => update(i, "factor", "window", Number(e.target.value))} /></label>
      <div className="daily-checks">{Object.entries(uses).map(([key, title]) => <label key={key}><input type="checkbox" checked={layer.uses.includes(key)} onChange={e => { const next = e.target.checked ? [...layer.uses, key] : layer.uses.filter(x => x !== key); if (next.length) { const copy = structuredClone(layers); copy[i] = {...fresh(), ...copy[i], uses: next}; onChange(copy); } }} />{title}</label>)}</div>
      {layer.uses.includes("rank") && <label>排序<select value={layer.direction} onChange={e => update(i, null, "direction", e.target.value)}><option value="descending">数值大优先</option><option value="ascending">数值小优先</option></select></label>}
      {["filter", "exit"].filter(key => layer.uses.includes(key)).map(key => <div key={key}><label>{key === "filter" ? "保留条件" : "退出条件"}<select value={layer[key]?.operator} onChange={e => update(i, key, "operator", e.target.value)}>{[">", ">=", "<", "<=", "=="].map(op => <option key={op}>{op}</option>)}</select></label>{numeric(i, key, "threshold", "阈值（0.05 = 5%）")}{key === "exit" && numeric(i, key, "fraction", "卖出比例（1 = 全部）")}</div>)}
      {layer.uses.includes("position") && <><p className="daily-help">目标比例 = 基础比例 + 系数 × 因子值，再限制在上下限内。</p><div className="daily-two">{numeric(i, "position", "intercept", "基础比例")}{numeric(i, "position", "slope", "系数")}{numeric(i, "position", "min", "下限")}{numeric(i, "position", "max", "上限")}</div><label>已有持仓<select value={String(layer.position.rebalance_existing)} onChange={e => update(i, "position", "rebalance_existing", e.target.value === "true")}><option value="false">只影响新买入</option><option value="true">也对已有持仓调仓</option></select></label></>}
      <button type="button" className="daily-text-button" onClick={() => onChange(layers.filter((_, j) => i !== j))}>移除此层</button>
    </div>)}
    <button type="button" className="daily-text-button" onClick={() => onChange([...layers, fresh()])}>＋ 添加因子</button>
  </details>;
}
