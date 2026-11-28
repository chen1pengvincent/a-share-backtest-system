import React, { useEffect, useState } from "react";
import { api } from "./api.js";

const AMENDMENTS = [
  ["cash_net_per_share", "每股明确税后现金（元）", "text"],
  ["taxable_stock_per_share", "每股原股份对应的送转应税金额（元）", "text"],
  ["bonus_tax_acquisition_date", "新增股份税务取得日", "date"],
  ["pay_date", "现金派发日", "date"],
  ["share_available_date", "新增股份可卖日", "date"],
];
const ISSUE_TERMS = [
  ["record_date", "股权登记日", "date"],
  ["ex_date", "除权除息日", "date"],
  ["retained_ratio", "每股原股份保留比例（普通分红送转为1）", "text"],
  ["bonus_ratio", "每股原股份新增股数（没有送转须明确填0）", "text"],
  ["cash_gross_per_share", "每股税前现金（没有现金须明确填0）", "text"],
];
function issueKey(item) {
  return "issue:" + item.issue_id + ":" + item.security_id;
}
function knownIssueTerms(item) {
  if (item.known_terms) return { ...item.known_terms };
  const dates = item.issue.dates || {};
  const result = { kind: "distribution", retained_ratio: "1" };
  for (const key of ["record_date", "ex_date", "pay_date"]) {
    const value = dates[key];
    if (typeof value === "string" && /^\d{8}$/.test(value))
      result[key] =
        `${value.slice(0, 4)}-${value.slice(4, 6)}-${value.slice(6)}`;
  }
  return result;
}

export function V04CorporateActions({ accountId, datasetId, onSaved }) {
  const [view, setView] = useState(null),
    [actionId, setActionId] = useState(""),
    [sourceId, setSourceId] = useState("");
  const [file, setFile] = useState(null),
    [description, setDescription] = useState(""),
    [url, setUrl] = useState("");
  const [published, setPublished] = useState(""),
    [reason, setReason] = useState("");
  const [day, setDay] = useState(
    new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Shanghai" }),
  );
  const [amendments, setAmendments] = useState({}),
    [allocation, setAllocation] = useState("");
  const [preview, setPreview] = useState(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [message, setMessage] = useState("");
  useEffect(() => {
    setView(null);
    setPreview(null);
    setMessage("");
  }, [accountId, datasetId]);
  async function act(fn) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  }
  async function load() {
    const params = new URLSearchParams();
    if (datasetId) params.set("dataset_id", datasetId);
    const result = await api(
      `/v04/accounts/${encodeURIComponent(accountId)}/corporate?${params}`,
    );
    setView(result);
    const firstIssue = result.source_issues?.[0];
    setActionId(
      firstIssue ? issueKey(firstIssue) : result.actions[0]?.revision_id || "",
    );
    setAmendments(firstIssue ? knownIssueTerms(firstIssue) : {});
    setPreview(null);
    return result;
  }
  const action = view?.actions.find((item) => item.revision_id === actionId);
  const issue = view?.source_issues?.find(
    (item) => issueKey(item) === actionId,
  );
  const blocks = (view?.blocks || []).filter((item) =>
    issue
      ? item.issue_id === issue.issue_id &&
        item.security_id === issue.security_id
      : item.event_id === action?.event_id,
  );
  return (
    <details className="v04-json">
      <summary>分红送股进度与原件补充</summary>
      <p className="v04-note">
        普通事件按登记日持仓自动处理。这里只处理系统明确列出的缺项；先保存原件、预览影响，再应用。已入账金额不会因补证被静默覆盖。
      </p>
      <button disabled={busy || !accountId} onClick={() => act(load)}>
        读取该账户的公司行为
      </button>
      {error && (
        <p role="alert" className="notice danger">
          {error}
        </p>
      )}
      {message && <p role="status">{message}</p>}
      {view && (
        <>
          <p>
            待核验 {view.blocks.length} 项；已登记权益 {view.rights.length}{" "}
            项。税务政策：
            {view.corporate_policy?.tax_profile === "cn_individual_a_share"
              ? "普通A股个人税制（模拟账户）"
              : view.corporate_policy?.tax_profile === "explicit_net"
                ? "有来源的明确税后金额"
                : "未配置"}
            。
          </p>
          {view.blocks.length > 0 && (
            <ul>
              {view.blocks.map((item) => (
                <li key={item.id}>
                  {item.security_id}：
                  {typeof item.required_evidence === "string"
                    ? item.required_evidence
                    : "须核验具体股份分配或事件条款"}
                  <details>
                    <summary>查看核验依据</summary>
                    <pre>{JSON.stringify(item, null, 2)}</pre>
                  </details>
                </li>
              ))}
            </ul>
          )}
          <details>
            <summary>查看已登记的权益、股份和到账进度</summary>
            <pre>{JSON.stringify(view.rights, null, 2)}</pre>
          </details>
          {view.blocks.length > 0 && (
            <>
              <h4>保存补充原件</h4>
              <div className="form-grid">
                <label>
                  实施公告或账户记录（PDF、文本、JSON，最大600KiB）
                  <input
                    type="file"
                    accept=".pdf,.txt,.json"
                    onChange={(event) =>
                      setFile(event.target.files?.[0] || null)
                    }
                  />
                </label>
                <label>
                  用于核对的条款、页码或记录说明
                  <textarea
                    value={description}
                    onChange={(event) => setDescription(event.target.value)}
                  />
                </label>
                <label>
                  原文网址（如有）
                  <input
                    value={url}
                    onChange={(event) => setUrl(event.target.value)}
                  />
                </label>
                <label>
                  已核实的公开时间（上海时间，不清楚则留空）
                  <input
                    type="datetime-local"
                    value={published}
                    onChange={(event) => setPublished(event.target.value)}
                  />
                </label>
              </div>
              <button
                disabled={busy || !file || !description.trim()}
                onClick={() =>
                  act(async () => {
                    if (file.size > 600 * 1024)
                      throw new Error(
                        "原件超过600KiB，请选相关完整公告或分册。",
                      );
                    const encoded = await new Promise((resolve, reject) => {
                      const reader = new FileReader();
                      reader.onload = () =>
                        resolve(String(reader.result).split(",")[1]);
                      reader.onerror = reject;
                      reader.readAsDataURL(file);
                    });
                    const saved = await api("/v04/corporate/sources", {
                      name: file.name,
                      content_base64: encoded,
                      description,
                      source_url: url || null,
                      published_at: published ? published + ":00+08:00" : null,
                    });
                    await load();
                    setSourceId(saved.id);
                    setMessage(
                      "原件已保存，实际取得和校验时刻由本机记录；没有补填未知公开时间。",
                    );
                  })
                }
              >
                保存原件
              </button>
              <h4>补充具体条款</h4>
              <div className="form-grid">
                <label>
                  事件版本
                  <select
                    value={actionId}
                    onChange={(event) => {
                      setActionId(event.target.value);
                      const selected = view.source_issues?.find(
                        (item) => issueKey(item) === event.target.value,
                      );
                      setAmendments(selected ? knownIssueTerms(selected) : {});
                      setPreview(null);
                    }}
                  >
                    {(view.source_issues || []).map((item) => (
                      <option key={issueKey(item)} value={issueKey(item)}>
                        {item.security_id} · 原件缺项，须补齐完整条款
                      </option>
                    ))}
                    {view.actions.map((item) => (
                      <option key={item.revision_id} value={item.revision_id}>
                        {item.security_id} · 登记 {item.record_date} · 除权{" "}
                        {item.ex_date}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  引用原件
                  <select
                    value={sourceId}
                    onChange={(event) => {
                      setSourceId(event.target.value);
                      setPreview(null);
                    }}
                  >
                    <option value="">请选择已保存原件</option>
                    {view.sources.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.source.original_name} · {item.source.description}
                      </option>
                    ))}
                  </select>
                </label>
                {issue && (
                  <label>
                    事件类别
                    <select
                      value={amendments.kind || "distribution"}
                      onChange={(event) => {
                        setAmendments({
                          ...amendments,
                          kind: event.target.value,
                        });
                        setPreview(null);
                      }}
                    >
                      <option value="distribution">现金分红或送转</option>
                      <option value="split">拆股或并股</option>
                    </select>
                  </label>
                )}
                {[...(issue ? ISSUE_TERMS : []), ...AMENDMENTS].map(
                  ([key, label, type]) => (
                    <label key={key}>
                      {label}
                      <input
                        type={type}
                        value={amendments[key] || ""}
                        onChange={(event) => {
                          setAmendments({
                            ...amendments,
                            [key]: event.target.value,
                          });
                          setPreview(null);
                        }}
                        placeholder="只填写原件能证明的缺项"
                      />
                    </label>
                  ),
                )}
                <label>
                  本次处理的业务日期
                  <input
                    type="date"
                    value={day}
                    onChange={(event) => {
                      setDay(event.target.value);
                      setPreview(null);
                    }}
                  />
                </label>
                <label>
                  核验结论
                  <textarea
                    value={reason}
                    onChange={(event) => {
                      setReason(event.target.value);
                      setPreview(null);
                    }}
                  />
                </label>
              </div>
              <details>
                <summary>
                  零碎股的逐批分配记录（仅有明确实际分配或已声明模拟假设时使用）
                </summary>
                <p>
                  不可把小数股直接截去。正式逐日模拟只接受有来源的账户分配；保留原批次及税务取得日期。请核对下方原始账户后填写完整分配对象。
                </p>
                <textarea
                  rows={7}
                  value={allocation}
                  onChange={(event) => {
                    setAllocation(event.target.value);
                    setPreview(null);
                  }}
                  placeholder="留空表示没有补充股份分配"
                />
              </details>
              <button
                disabled={
                  busy ||
                  !datasetId ||
                  (!action && !issue) ||
                  !sourceId ||
                  !blocks.length ||
                  !reason.trim() ||
                  !day
                }
                onClick={() =>
                  act(async () => {
                    const result = await api(
                      `/v04/accounts/${encodeURIComponent(accountId)}/corporate/preview`,
                      {
                        dataset_id: datasetId,
                        ...(issue
                          ? {
                              source_issue_id: issue.issue_id,
                              security_id: issue.security_id,
                              terms: Object.fromEntries(
                                Object.entries(amendments).filter(([, value]) =>
                                  value.trim(),
                                ),
                              ),
                            }
                          : {
                              event_id: action.event_id,
                              revision_id: action.revision_id,
                            }),
                        source_id: sourceId,
                        amendments: Object.fromEntries(
                          Object.entries(amendments).filter(([, value]) =>
                            value.trim(),
                          ),
                        ),
                        review_ids: blocks.map((item) => item.id),
                        reason,
                        effective_date: day,
                        business_event_id:
                          "corporate-review-" + crypto.randomUUID(),
                        allocation: allocation.trim()
                          ? JSON.parse(allocation)
                          : null,
                      },
                    );
                    setPreview(result);
                    setMessage("");
                  })
                }
              >
                先预览处理影响
              </button>
              {preview && (
                <div className="notice">
                  <p>
                    本次将处理 {preview.impact.cleared_review_ids.length}{" "}
                    项核验记录。现金：{preview.impact.cash_before} →{" "}
                    {preview.impact.cash_after}；持仓股份
                    {preview.impact.lots_changed ? "会变化" : "本次不变"}。
                  </p>
                  <p>{preview.impact.next_step}</p>
                  <button
                    disabled={busy}
                    onClick={() =>
                      act(async () => {
                        const saved = await api(
                          `/v04/accounts/${encodeURIComponent(accountId)}/corporate/apply`,
                          { preview_id: preview.id },
                        );
                        setMessage(saved.next_step);
                        setPreview(null);
                        await load();
                        if (onSaved) await onSaved();
                      })
                    }
                  >
                    按此预览应用补证
                  </button>
                </div>
              )}
            </>
          )}
        </>
      )}
    </details>
  );
}
