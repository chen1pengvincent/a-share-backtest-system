export const pages = [
  ["home", "工作台", "overview"],
  ["daily-backtests", "日线回测", "chart"],
  ["v04", "v0.4 研究与账户", "layers"],
  ["strategies", "策略编辑", "code"],
  ["data", "数据中心", "database"],
  ["backtest", "回测配置", "play"],
  ["results", "回测详情", "chart"],
  ["research", "因子研究", "layers"],
  ["macro", "宏观研究", "globe"],
  ["daily", "每日研究", "calendar"],
  ["settings", "连接与迁移", "settings"],
];
export const statusLabels = {
  queued: "排队中",
  pending: "等待执行",
  running: "运行中",
  cancelling: "正在取消",
  cancelled: "已取消",
  interrupted: "已中断",
  failed: "失败",
  blocked: "已阻断",
  completed: "已完成",
  complete: "已完成",
  succeeded: "已完成",
  success: "已完成",
  incomplete: "未完成",
  partial: "已保存部分原始数据",
  completed_raw: "原始请求已完成 · 尚未核验",
  valid: "有效价格标签",
  invalid: "无效标签",
  immature: "尚未成熟",
  available: "可用",
  unavailable: "不可用",
  unverified: "未核验",
  configured_unverified: "已配置 · 连接另核验",
  accepted_empty: "请求接受 · 空结果",
  configured: "已配置",
  missing: "未配置",
  accepted: "请求已接受",
  zero_trades: "零交易",
  permission_denied: "无权限",
  rate_limited: "限流等待",
  network_error: "网络异常",
  validation_reconciled: "已恢复凭据启用 · 未再次付费",
  activation_reconciled: "已核对既有凭据切换 · 未再次付费",
};
export const evidenceLabels = {
  synthetic: "合成示例",
  real_unverified: "真实 · 未核验",
  verified: "已核验数据",
  research_model: "真实数据＋研究假设",
};
export const isActive = (status) =>
  ["queued", "pending", "running", "cancelling"].includes(status);
export const isSuccessful = (status) =>
  ["completed", "complete", "succeeded", "success", "zero_trades"].includes(
    status,
  );
export function formatValue(value, format) {
  if (value === null || value === undefined || value === "") return "不可计算";
  if (typeof value === "object") {
    if (value.value !== undefined) return formatValue(value.value, format);
    return value.reason || value.message || JSON.stringify(value);
  }
  if (
    typeof value === "number" ||
    (typeof value === "string" && /^-?\d+(\.\d+)?$/.test(value))
  ) {
    const n = Number(value);
    if (!Number.isFinite(n)) return "不可计算";
    if (format === "pct") return `${(n * 100).toFixed(2)}%`;
    if (format === "money")
      return n.toLocaleString("zh-CN", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      });
    return n.toLocaleString("zh-CN", { maximumFractionDigits: 4 });
  }
  return String(value);
}
export function formatTime(value) {
  if (!value) return "尚无记录";
  const d = new Date(value);
  return Number.isNaN(d.getTime())
    ? String(value)
    : d.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
}
export function parseObject(text, name = "规格") {
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    throw new Error(`${name}不是有效的 JSON，请检查逗号、引号和括号。`);
  }
  if (data === null || Array.isArray(data) || typeof data !== "object")
    throw new Error(`${name}需要一个 JSON 对象。`);
  return data;
}
export function parseArray(text, name = "记录") {
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    throw new Error(`${name}不是有效的 JSON，请检查逗号、引号和括号。`);
  }
  if (!Array.isArray(data)) throw new Error(`${name}需要一个 JSON 数组。`);
  return data;
}
export function nonceFromLocation(location) {
  const fragment = location.hash.slice(1);
  const params = new URLSearchParams(fragment);
  return (
    params.get("nonce") ||
    params.get("bootstrap") ||
    (fragment && !fragment.includes("=") ? fragment : null)
  );
}
export function resultPayload(run) {
  return run?.result || run || {};
}
export function coverageText(coverage) {
  if (!coverage || (!coverage.start_date && !coverage.end_date))
    return "覆盖范围未报告";
  return `${coverage.start_date || "未知"} — ${coverage.end_date || "未知"}`;
}
export function rollingVariantLabel(attempt) {
  return attempt.phase === "continuous_test"
    ? "按各年冻结方案"
    : attempt.variant_id || "固定基线";
}
export function seriesFromRun(run) {
  const result = resultPayload(run);
  const rows = result.equity_curve || [];
  return {
    dates: rows.map((row) => row.date),
    strategy: rows.map((row) =>
      finite(row.nav ?? row.net_value ?? row.normalized_equity),
    ),
    benchmark: rows.map((row) =>
      finite(row.benchmark_nav ?? row.benchmark_net_value),
    ),
    excess: rows.map((row) => finite(row.excess ?? row.excess_return)),
  };
}
function finite(value) {
  return value !== null && value !== undefined && Number.isFinite(Number(value))
    ? Number(value)
    : null;
}
