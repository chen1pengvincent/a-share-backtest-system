import { singleFlight } from "./refresh.js";

export function createAIStatusActions(request) {
  return {
    refresh: singleFlight(() => request("/ai/status")),
    check: singleFlight(() => request("/ai/status/check", {})),
  };
}

export function credentialSaveBlockReason({
  busy,
  reading,
  hasKey,
  confirmed,
  status,
}) {
  if (busy)
    return "正在处理上一项操作，请等待结果；已输入的 Key 不会因此清空。";
  if (reading)
    return "正在核验预算与凭据状态，请完成可能出现的 macOS 确认；核验不会清空已输入的 Key。";
  if (!status?.budget || status.budget_status !== "verified")
    return "保存前请先点击上方“手动核验预算与凭据状态”，直到页面显示本轮次数和费用额度；不用重新输入 Key。";
  if (status.budget.closed)
    return "本轮付费授权已关闭，不能继续保存并进行连接测试。";
  if (!hasKey) return "请在上方密码框输入 DeepSeek API Key，不要发到聊天。";
  if (!confirmed) return "请核对页面列出的合成连接测试与费用，再勾选确认。";
  return "";
}
