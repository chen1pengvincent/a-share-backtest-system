import React, { useEffect, useRef, useState } from "react";
import { api } from "./api.js";

const TABLES = [
  ["rows", "因子与标签"],
  ["base_hits", "基础命中"],
  ["candidate_trace", "候选与排除"],
  ["candidates", "最终候选"],
  ["candidate_differences", "与基线的候选差异"],
  ["universe_results", "股票池资格"],
  ["exit_checks", "退出检查"],
  ["position_management", "持仓管理"],
  ["coverage", "资料覆盖"],
  ["fills", "成交"],
  ["equity_curve", "账户净值"],
  ["execution_constraints", "执行限制"],
  ["conditional_rows", "条件性探索样本"],
  ["group_members", "分组成员"],
  ["split_training", "训练样本"],
  ["split_purged_overlap", "跨界剔除样本"],
  ["split_validation", "验证样本"],
];

export function V04SavedRows({ report }) {
  const outcome = report.result || report;
  const choices = outcome.results || [outcome];
  const [table, setTable] = useState(
    report.type === "factor" ? "rows" : "base_hits",
  );
  const [day, setDay] = useState(report.request?.study?.start_date || "");
  const [security, setSecurity] = useState("");
  const [status, setStatus] = useState("");
  const [version, setVersion] = useState(choices[0]?.strategy_version || "");
  const [layer, setLayer] = useState("");
  const selected =
    choices.find((item) => item.strategy_version === version) || choices[0];
  const layers = selected?.strategy_factor_diagnostics || [];
  const tables =
    layer === ""
      ? TABLES
      : TABLES.filter(([key]) =>
          [
            "rows",
            "group_members",
            "split_training",
            "split_purged_overlap",
            "split_validation",
          ].includes(key),
        );
  const [page, setPage] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const activeRequest = useRef(0);
  const currentSelection = useRef("");
  currentSelection.current = JSON.stringify([
    report.id,
    table,
    day,
    security,
    status,
    version,
    layer,
  ]);
  useEffect(() => {
    activeRequest.current += 1;
    setBusy(false);
    setPage(null);
    setError("");
  }, [report.id, table, day, security, status, version, layer]);
  useEffect(() => {
    setTable(report.type === "factor" ? "rows" : "base_hits");
    setDay(report.request?.study?.start_date || "");
    setVersion(
      (report.result?.results || [report.result])[0]?.strategy_version || "",
    );
    setPage(null);
    setError("");
    setLayer("");
  }, [report.id]);
  function query(offset = 0) {
    const params = new URLSearchParams({
      table,
      offset: String(offset),
      limit: "50",
    });
    if (day) params.set("date", day);
    if (security.trim()) params.set("security_id", security.trim());
    if (status.trim()) params.set("status", status.trim());
    if (version) params.set("strategy_version", version);
    if (layer !== "") params.set("layer_index", layer);
    return params;
  }
  async function load(offset = 0) {
    const sequence = ++activeRequest.current;
    const selection = currentSelection.current;
    const stillCurrent = () =>
      activeRequest.current === sequence &&
      currentSelection.current === selection;
    setBusy(true);
    setError("");
    try {
      const result = await api(
        `/v04/runs/${encodeURIComponent(report.id)}/rows?${query(offset)}`,
      );
      if (stillCurrent()) setPage(result);
    } catch (failure) {
      if (stillCurrent()) setError(failure.message);
    } finally {
      if (stillCurrent()) setBusy(false);
    }
  }
  return (
    <section className="v04-saved-rows">
      <h3>完整明细</h3>
      <p className="v04-note">
        每页从保存的完整结果读取。先按日期查看可减少等待；日期留空可筛选全区间。摘要中的前200行只作预览，统计使用全部样本。
      </p>
      <div className="form-grid">
        <label>
          结果表
          <select
            value={table}
            onChange={(e) => {
              setTable(e.target.value);
              setPage(null);
            }}
          >
            {tables.map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label>
          业务日期
          <input
            type="date"
            value={day}
            onChange={(e) => {
              setDay(e.target.value);
              setPage(null);
            }}
          />
        </label>
        <label>
          证券身份
          <input
            value={security}
            onChange={(e) => {
              setSecurity(e.target.value);
              setPage(null);
            }}
            placeholder="留空查看全部证券"
          />
        </label>
        <label>
          状态
          <input
            value={status}
            onChange={(e) => {
              setStatus(e.target.value);
              setPage(null);
            }}
            placeholder="留空查看全部状态"
          />
        </label>
        {choices.length > 1 && (
          <label>
            策略版本
            <select
              value={version}
              onChange={(e) => {
                setVersion(e.target.value);
                setLayer("");
                setPage(null);
              }}
            >
              {choices.map((item, index) => (
                <option
                  key={item.strategy_version}
                  value={item.strategy_version}
                >
                  {index === 0 ? "基线" : `变体 ${index}`} ·{" "}
                  {item.strategy_version.slice(0, 12)}
                </option>
              ))}
            </select>
          </label>
        )}
        {layers.length > 0 && (
          <label>
            查看范围
            <select
              value={layer}
              onChange={(e) => {
                setLayer(e.target.value);
                setTable(e.target.value === "" ? "base_hits" : "rows");
                setPage(null);
              }}
            >
              <option value="">策略与账户</option>
              {layers.map((item) => (
                <option key={item.layer_index} value={String(item.layer_index)}>
                  因子第 {item.layer_index + 1} 层 ·{" "}
                  {item.factor_version.slice(0, 12)}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      <div className="v04-actions">
        <button disabled={busy} onClick={() => load(0)}>
          {busy ? "读取中…" : "读取完整结果"}
        </button>
        <a
          href={`/api/v1/v04/runs/${encodeURIComponent(report.id)}/export?${query()}`}
          download
        >
          下载全部筛选行 CSV
        </a>
        <a
          href={`/api/v1/v04/runs/${encodeURIComponent(report.id)}/export?table=all`}
          download
        >
          下载报告与全部明细 JSON
        </a>
      </div>
      {error && (
        <p role="alert" className="notice danger">
          {error}
        </p>
      )}
      {page && (
        <>
          <p>
            筛选结果共 {page.total} 行，当前第{" "}
            {page.total ? page.offset + 1 : 0}–{page.offset + page.rows.length}{" "}
            行。
          </p>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>日期</th>
                  <th>证券</th>
                  <th>状态</th>
                  <th>因子值</th>
                  <th>标签值</th>
                  <th>完整字段</th>
                </tr>
              </thead>
              <tbody>
                {page.rows.map((row, index) => (
                  <tr key={`${page.offset}-${index}`}>
                    <td>{row.date || "—"}</td>
                    <td>{row.security_id || "—"}</td>
                    <td>{row.status || row.factor_status || "—"}</td>
                    <td>{row.factor_value ?? "—"}</td>
                    <td>{row.label_value ?? "—"}</td>
                    <td>
                      <details>
                        <summary>展开</summary>
                        <pre>{JSON.stringify(row, null, 2)}</pre>
                      </details>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="v04-actions">
            <button
              disabled={busy || !page.offset}
              onClick={() => load(Math.max(0, page.offset - page.limit))}
            >
              上一页
            </button>
            <button
              disabled={busy || !page.has_more}
              onClick={() => load(page.offset + page.limit)}
            >
              下一页
            </button>
          </div>
        </>
      )}
    </section>
  );
}
