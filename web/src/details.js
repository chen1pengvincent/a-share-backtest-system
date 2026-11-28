export const detailTableLabels = {
  scope_years: "逐年覆盖与缺口",
  scope_security_years: "逐证券、逐年资料覆盖",
  scope_registry: "完整历史候选登记",
  scope_gaps: "逐证券未解决问题",
  equity_curve: "完整逐日权益与持仓",
  signals: "逐日信号",
  orders: "订单与拒单",
  fills: "成交记录",
  ledger: "账户账本",
  closed_trades: "已闭合交易",
  open_trades: "未闭合交易",
  labels: "逐行价格标签",
  derived_equity_curve: "分段与滑点场景 · 逐日权益与持仓",
  derived_signals: "分段与滑点场景 · 信号",
  derived_orders: "分段与滑点场景 · 订单与拒单",
  derived_fills: "分段与滑点场景 · 成交",
  derived_ledger: "分段与滑点场景 · 账户账本",
  derived_closed_trades: "分段与滑点场景 · 已闭合交易",
  derived_open_trades: "分段与滑点场景 · 未闭合交易",
};

export function validateDetailPage(value, expected) {
  const { detailId, table, offset, limit, total } = expected;
  if (
    !value ||
    value.detail_id !== detailId ||
    value.table !== table ||
    value.offset !== offset ||
    value.limit !== limit ||
    value.total !== total ||
    !Number.isSafeInteger(total) ||
    total < 0 ||
    !Array.isArray(value.rows) ||
    value.rows.length !== Math.min(limit, Math.max(0, total - offset)) ||
    value.rows.some(
      (row) => !row || Array.isArray(row) || typeof row !== "object",
    )
  ) {
    throw new Error(
      "明细回执与当前表、页码或登记行数不一致；本页未展示，请核对原始记录。",
    );
  }
  return value;
}
