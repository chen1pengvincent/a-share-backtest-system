import { formatValue, parseObject } from "./contracts.js";

export const researchObjectives = {
  total_return: { label: "税费后累计收益", direction: "maximize" },
  sharpe: { label: "夏普比率", direction: "maximize" },
  max_drawdown: { label: "最大回撤", direction: "minimize" },
};

export function objectiveLabel(metric, direction) {
  const item = researchObjectives[metric];
  if (!item) return metric ? `未收录目标：${metric}` : "旧记录未报告";
  if (direction && direction !== item.direction)
    return `${item.label} · 方向与合同不一致`;
  return `${item.label} · ${item.direction === "minimize" ? "越低越好" : "越高越好"}`;
}

export function objectiveValue(value, metric) {
  // Backend Decimal strings can use exponent notation. Keep the metric's unit
  // instead of displaying a bare exponent as though it were a percentage.
  const numeric =
    typeof value === "string" && /^-?\d+(?:\.\d+)?[eE][+-]?\d+$/.test(value)
      ? Number(value)
      : value;
  return formatValue(
    numeric,
    ["total_return", "max_drawdown", "incremental_total_return"].includes(
      metric,
    )
      ? "pct"
      : "number",
  );
}

export function adoptionLabel(assessment) {
  if (!assessment || assessment.status === "not_registered")
    return "未登记采用门槛";
  if (assessment.status === "passed" && assessment.meets_criteria === true)
    return "达到数值门槛 · 仍需人工决定";
  if (assessment.status === "failed" && assessment.meets_criteria === false)
    return "未达到数值门槛";
  if (assessment.status === "blocked") return "指标不可核验 · 尚不能判断";
  return "判断记录不完整 · 尚不能判断";
}

export function criterionLabel(key) {
  return (
    {
      min_total_return: "最低累计收益",
      min_incremental_total_return: "相对基线最低收益增量",
      max_drawdown_lte: "最大回撤上限",
    }[key] ||
    key ||
    "未报告"
  );
}

// Update only the requested field. Family generation and manual JSON editing
// continue to use the same protocol; an empty threshold means unregistered.
export function patchResearchProtocol(text, section, key, value) {
  const protocol = parseObject(text, "滚动研究协议");
  if (section === "selection" && key === "metric") {
    const objective = researchObjectives[value];
    if (!objective) throw new Error("请选择本版支持的调参主目标。");
    protocol.selection = {
      ...protocol.selection,
      metric: value,
      direction: objective.direction,
      tie_break: "grid_order",
    };
  } else if (
    (section === "risk_constraints" && key === "max_drawdown_lte") ||
    (section === "adoption_criteria" &&
      [
        "min_total_return",
        "min_incremental_total_return",
        "max_drawdown_lte",
      ].includes(key))
  ) {
    protocol[section] = { ...protocol[section] };
    if (value === "") delete protocol[section][key];
    else protocol[section][key] = value;
  } else throw new Error("未支持的研究门槛字段。");
  return JSON.stringify(protocol, null, 2);
}
