import fs from "node:fs";
import { glossary, termsById, resolveTerm, resolveField, pageTopics, statusTerms, issueTerms } from "../src/glossary.js";
import { pages, statusLabels, evidenceLabels } from "../src/contracts.js";

const root = new URL("../../", import.meta.url);
const source = ["main.jsx", "DataReview.jsx"].map((name) => fs.readFileSync(new URL(`web/src/${name}`, root), "utf8")).join("\n");
const aiSource = fs.readFileSync(new URL("web/src/AIControls.jsx", root), "utf8");
const escape = (value) => String(value).replaceAll("|", "\\|").replaceAll("\n", " ");
const sourceLinks = (value) => value.split(" · ").map((path) => `[${path}](${path.startsWith("docs/") ? path.slice(5) : "../" + path})`).join("、");
let text = "# 界面术语表\n\n此文档由 `web/src/glossary.js` 的同一份离线词典生成，执行 `npm run glossary:docs` 可更新。解释基于本机实现与合同；它不是投资建议、数据认证或策略表现保证。悬停、键盘聚焦和点击问号都能阅读；不调用 AI、不读取密钥。\n\n未知字段保留原名、原值和层级，并明确显示未收录。JSON 解释不会改变原始输入，完整原文仍可复制。\n\n";
for (const term of glossary) {
  text += `## ${term.title}\n\n${term.summary}\n\n${term.detail}\n\n- 单位与范围：${term.unit}\n`;
  if (term.example) text += `- 例子：${term.example}\n`;
  text += `- 容易误解：${term.caution}\n- 定义依据：${sourceLinks(term.source)}\n- 稳定词条：\`${term.id}\`\n\n`;
}
fs.writeFileSync(new URL("docs/GLOSSARY.md", root), text);

const groups = [
  ["输入字段", /<Field\s+label="([^"]+)"/g],
  ["指标卡", /<Metric\s+label="([^"]+)"/g],
  ["表格列", /label:\s*"([^"]+)"/g],
  ["图表与面板", /<Panel\s+title="([^"]+)"/g],
];
const lines = [];
for (const [kind, re] of groups) {
  for (const label of new Set([...source.matchAll(re)].map((match) => match[1]))) lines.push({ kind, label, id: resolveTerm(label) });
}
const metricSource = source.slice(source.indexOf("const metricDefinitions"), source.indexOf("function Results"));
const detailLabels = source.slice(source.indexOf("function DynamicTable"), source.indexOf("function PagedDetailTable"));
for (const match of detailLabels.matchAll(/\s([a-z_]+): "([^"]+)"/g)) lines.push({ kind: "动态明细表头", label: match[2], id: resolveTerm(match[2]) || resolveField(match[1]) });
for (const match of metricSource.matchAll(/\["[a-z_]+", "([^"]+)"/g)) lines.push({ kind: "账户指标", label: match[1], id: resolveTerm(match[1]) });
for (const label of ["起始资金（元）", "佣金比例", "最低佣金（元）", "单边滑点（基点）", "历史成交量参与上限", "输入 Token", "验证并更换 Token"]) lines.push({ kind: "动态输入标题", label, id: resolveTerm(label) });
for (const [status, label] of Object.entries({ ...statusLabels, ...evidenceLabels })) lines.push({ kind: "状态与证据", label: `${label} (${status})`, id: statusTerms[status] });
for (const [code, id] of Object.entries(issueTerms)) lines.push({ kind: "已知错误原因", label: code, id });
for (const match of aiSource.matchAll(/<AIField\s+([^>]+)>/g)) {
  const label = match[1].match(/label="([^"]+)"/)?.[1];
  const id = match[1].match(/termId="([^"]+)"/)?.[1];
  if (label) lines.push({ kind: "AI 输入字段", label, id });
}
for (const match of aiSource.matchAll(/<AIPanel\s+title="([^"]+)"/g)) lines.push({ kind: "AI 面板", label: match[1], id: "ai" });
for (const match of aiSource.matchAll(/<TermLabel\s+termId="([^"]+)">([^<]+)<\/TermLabel>/g)) lines.push({ kind: "AI 预算与确认", label: match[2].trim(), id: match[1] });
const missing = lines.filter((line) => !line.id);
let coverage = "# 界面术语覆盖清单\n\n由 `npm run glossary:docs` 从公共组件调用点及词典生成。此清单证明静态绑定存在，不替代语义审查和真实 Chrome 验收。自由输入的策略名、证券身份和未知 JSON 字段不自动生成定义。\n\n";
coverage += `当前词条 ${glossary.length} 项，已登记入口 ${lines.length} 项；缺少绑定 ${missing.length} 项。\n\n`;
coverage += "## 九页入口\n\n| 页面 | 页内主要术语 |\n|---|---|\n";
for (const [page, name] of pages) coverage += `| ${name} | ${(pageTopics[page] || []).map((id) => termsById[id].title).join("、")} |\n`;
coverage += "\n## 逐项覆盖\n\n| 位置 | 原标题或错误码 | 词条 |\n|---|---|---|\n";
for (const line of lines) coverage += `| ${line.kind} | ${escape(line.label)} | ${line.id ? `${termsById[line.id].title} / \`${line.id}\`` : "待补齐"} |\n`;
coverage += "\n## 交互与边界验收\n\n- 静态检查：所有已登记字段、表头、指标与状态指向存在的词条；关键计算口径、未知字段、金额预算与次数预算歧义、训练证券日与日收益同名字段、原值保留和字段数量上限有独立检查。\n- 离线实现：术语模块不包含网络请求和浏览器持久存储操作；本地服务不可达时仍能打开术语表。\n- 真实 Chrome：逐轮构建身份、悬停、焦点、Enter/Space、Esc、Tab 环绕、焦点归还、页面边缘、长表格滚动、缩放和窄屏结果见 `web/ACCEPTANCE.md`。不能以构建成功或旧包通过代替最终安装包验证。\n- 未知结构：未收录字段明确保留未知；只遍历至 12 层、前 200 个不同路径，每个数组前 12 项去重结构，完整 JSON 不裁剪。\n- 已发现首次反例：见 `evidence/glossary-first-failures.md`，保留同名 budget/observations 歧义、跨年账户标签及 macOS 文件名解析失败。\n";
fs.writeFileSync(new URL("docs/TERM_COVERAGE.md", root), coverage);
console.log(JSON.stringify({ terms: glossary.length, bindings: lines.length, missing: missing.length }));
if (missing.length) process.exitCode = 1;
