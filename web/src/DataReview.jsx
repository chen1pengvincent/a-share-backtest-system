import React, { useState } from "react";
import { api } from "./api.js";
import { formatTime } from "./contracts.js";
import { TermHelp, TermLabel } from "./Terminology.jsx";
import {
  normalizationContracts,
  normalizationIssues,
} from "./normalization.js";
const contractLabel = (value) =>
  normalizationContracts.find(([key]) => key === value)?.[1] || value;
const contractStatus = (value) =>
  value === "passed"
    ? "此项检查通过"
    : value === "blocked"
      ? "存在缺口，已阻断"
      : value || "未报告";

export function DataReview({ state, busy, enqueue, post, ui }) {
  const { Panel, Field, Table, Help, Button, Detail } = ui;
  const [chosen, setChosen] = useState([]);
  const [packPath, setPackPath] = useState("");
  const [packId, setPackId] = useState("");
  const [packDoc, setPackDoc] = useState(null);
  const [source, setSource] = useState(null);
  const [reportDoc, setReportDoc] = useState(null);
  const [maxRows, setMaxRows] = useState("5000000");
  const [checks, setChecks] = useState({});
  const [reviewNote, setReviewNote] = useState("");
  const [reviewConfirmed, setReviewConfirmed] = useState(false);
  const [reading, setReading] = useState(false);
  const [error, setError] = useState("");
  const resetReview = () => {
    setChecks({});
    setReviewNote("");
    setReviewConfirmed(false);
  };
  const read = async (path, update) => {
    setReading(true);
    setError("");
    try {
      update(await api(path));
    } catch (failure) {
      setError(failure.message);
    } finally {
      setReading(false);
    }
  };
  const choosePack = async (identity) => {
    setPackId(identity);
    setPackDoc(null);
    setSource(null);
    resetReview();
    if (identity)
      await read(`/evidence-packs/${encodeURIComponent(identity)}`, setPackDoc);
  };
  const report = reportDoc?.report || reportDoc;
  const sources = packDoc?.sources || packDoc?.pack?.sources || [];
  const reviewReady =
    packDoc?.id === packId &&
    reviewConfirmed &&
    reviewNote.trim().length >= 20 &&
    normalizationContracts.every(([key]) => checks[key] === true);
  return (
    <>
      <Panel title="检查原始数据并生成研究快照">
        <Help>
          选择已保存的原始集合逐项检查。没有证据包时也能生成缺口报告；只有六类资料全部通过、来源已在本机人工审查，服务端才可能发布已核验快照。未完成请求或文件哈希正确，都不能替代这些检查。
        </Help>
        <div className="candidate-picks">
          {(state.data_collections || []).map((item) => (
            <label className="checkbox" key={item.id}>
              <input
                type="checkbox"
                checked={chosen.includes(item.id)}
                disabled={busy || reading}
                onChange={(event) =>
                  setChosen((value) =>
                    event.target.checked
                      ? [...value, item.id]
                      : value.filter((id) => id !== item.id),
                  )
                }
              />
              <span>
                {item.id} ·{" "}
                {item.config?.start_date ||
                  item.coverage?.start_date ||
                  "日期见完整记录"}{" "}
                — {item.config?.end_date || item.coverage?.end_date || ""}
                {item.config?.research_scope && (
                  <> · 冻结个案：{item.config.research_scope.plan.selection.current_label || item.config.research_scope.plan.id}（不代表全市场）</>
                )}
              </span>
            </label>
          ))}
          {!state.data_collections?.length && (
            <p className="muted">
              先保存原始数据集合，之后才能进行规范化检查。
            </p>
          )}
        </div>
        <div className="form-grid">
          <Field label="用于核验的证据包">
            <select
              value={packId}
              disabled={busy || reading}
              onChange={(event) => choosePack(event.target.value)}
            >
              <option value="">不使用证据包 · 只检查并列出缺口</option>
              {(state.evidence_packs || []).map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name || item.id}
                </option>
              ))}
            </select>
          </Field>
          <Field label="本次规范化行数上限">
            <input
              type="number"
              min="1"
              max="50000000"
              step="1"
              required
              value={maxRows}
              onChange={(event) => setMaxRows(event.target.value)}
            />
          </Field>
        </div>
        <div className="form-footer">
          <span className="small muted">
            当前选中 {chosen.length} 个不可变原始版本
          </span>
          <Button
            disabled={
              busy ||
              reading ||
              !chosen.length ||
              !Number.isSafeInteger(Number(maxRows)) ||
              Number(maxRows) < 1 ||
              Number(maxRows) > 50000000 ||
              (Boolean(packId) && packDoc?.id !== packId)
            }
            onClick={() =>
              enqueue("/normalizations", {
                collection_ids: chosen,
                max_rows: Number(maxRows),
                ...(packId ? { evidence_pack_id: packId } : {}),
              })
            }
          >
            检查并尝试生成研究快照
          </Button>
        </div>
        {error && <Help danger>{error}</Help>}
        <h3 className="section-label">已保存的规范化报告</h3>
        <Table
          rows={state.normalizations || []}
          empty="尚无规范化报告。未生成报告不表示数据已通过。"
          columns={[
            {
              key: "id",
              label: "规范化报告",
              render: (value) => (
                <button
                  className="table-link mono"
                  disabled={reading}
                  onClick={() => {
                    setReportDoc(null);
                    read(
                      `/normalizations/${encodeURIComponent(value)}`,
                      setReportDoc,
                    );
                  }}
                >
                  {value}
                </button>
              ),
            },
            {
              key: "status",
              label: "检查状态",
              render: (value) =>
                value === "completed"
                  ? "规范化完成，快照另核对"
                  : contractStatus(value),
            },
            {
              key: "snapshot_id",
              label: "数据版本",
              render: (value) => value || "尚未发布快照",
            },
            { key: "created_at", label: "创建时间", render: formatTime },
          ]}
        />
        {report && (
          <div className="collection-detail">
            <h3>
              <TermLabel termId="normalization">六类数据检查</TermLabel>
            </h3>
            <Table
              rows={Object.entries(report.contracts || {}).map(
                ([contract, value]) => ({ contract, status: value.status }),
              )}
              columns={[
                { key: "contract", label: "核验类别", render: contractLabel },
                { key: "status", label: "检查状态", render: contractStatus },
              ]}
            />
            <Table
              rows={report.issues || []}
              empty="此报告未列出缺口；仍请核对最终状态与已发布快照身份。"
              columns={[
                { key: "contract", label: "核验类别", render: contractLabel },
                {
                  key: "code",
                  label: "缺口原因",
                  render: (value) => (
                    <>
                      <TermLabel
                        termId={
                          normalizationIssues[value]?.[1] || "normalization"
                        }
                      >
                        {normalizationIssues[value]?.[0] || value}
                      </TermLabel>
                      <small className="mono muted">{value}</small>
                    </>
                  ),
                },
                { key: "count", label: "缺口数量" },
                { key: "examples", label: "缺口样例" },
              ]}
            />
            <Detail
              title="已规范化字段样例（最多十二行）"
              value={report.normalized_preview || []}
            />
            <Detail title="范围、计数、来源与完整检查记录" value={reportDoc} />
          </div>
        )}
      </Panel>
      <Panel title="来源证据包与本机人工审查">
        {error && <Help danger>{error}</Help>}
        <p className="body-copy">
          证据包将历史事实与本地保存的来源文件连接起来。导入仅验证文件和引用是否完整；来源内容是否足以支持历史事实，需要你另行逐项核对。迁移后不会沿用另一台机器的审查授权。
        </p>
        <form
          onSubmit={async (event) => {
            event.preventDefault();
            await enqueue("/evidence-packs/import", { path: packPath });
          }}
        >
          <Field label="本机证据包 JSON 路径">
            <input
              value={packPath}
              required
              placeholder="/Users/…/evidence-pack.json"
              onChange={(event) => setPackPath(event.target.value)}
            />
          </Field>
          <Button
            type="submit"
            kind="secondary"
            disabled={busy || !packPath.trim()}
          >
            导入来源文件并检查完整性
          </Button>
        </form>
        {packDoc && (
          <div className="collection-detail">
            <p>
              <TermLabel termId="evidence_review">本机来源审查</TermLabel>：
              {packDoc.local_review?.status === "accepted"
                ? "已保存人工审查记录；事实范围仍以记录为准"
                : "尚未完成本机审查"}
            </p>
            <Detail
              title="证据包中的全部事实、范围与历史版本"
              value={packDoc}
            />
            <Table
              rows={sources}
              columns={[
                {
                  key: "id",
                  label: "来源标识",
                  render: (value) => (
                    <button
                      className="table-link"
                      disabled={reading}
                      onClick={() => {
                        setSource(null);
                        read(
                          `/evidence-packs/${encodeURIComponent(packId)}/sources/${encodeURIComponent(value)}`,
                          setSource,
                        );
                      }}
                    >
                      只读查看 {value}
                    </button>
                  ),
                },
                { key: "url", label: "来源网址" },
                { key: "published_at", label: "来源公开时间" },
                { key: "retrieved_at", label: "来源获取时间" },
                { key: "sha256", label: "来源文件指纹" },
              ]}
            />
            {source && (
              <div className="source-preview">
                <h3>来源原文 · 纯文本预览</h3>
                <p className="small muted">
                  {source.message}{" "}
                  {source.truncated
                    ? "这里只显示前 256 KiB，审查完整事实需另查原文件。"
                    : ""}
                </p>
                {typeof source.text === "string" ? (
                  <pre className="json-output" tabIndex={0}>
                    {source.text}
                  </pre>
                ) : (
                  <p>
                    本机只读预览无法展示这份二进制来源；请先在本机阅读器核对完整文件。
                  </p>
                )}
                <Detail
                  title="来源身份与本机文件位置"
                  value={{ ...source, text: undefined }}
                />
              </div>
            )}
            <h3 className="section-label">逐项核对后再登记审查</h3>
            <div className="candidate-picks">
              {normalizationContracts.map(([key, label, termId]) => (
                <div className="review-check" key={key}>
                  <label className="checkbox">
                    <input
                      type="checkbox"
                      checked={checks[key] === true}
                      onChange={(event) => {
                        setChecks((value) => ({
                          ...value,
                          [key]: event.target.checked,
                        }));
                        setReviewConfirmed(false);
                      }}
                    />
                    <span>{label}：已核对原文内容、适用证券与日期范围</span>
                  </label>
                  <TermHelp termId={termId} label={label} />
                </div>
              ))}
            </div>
            <Field label="本次审查依据与适用范围">
              <textarea
                rows={4}
                minLength={20}
                maxLength={4000}
                value={reviewNote}
                placeholder="记录实际查看的来源、如何对应事实、适用证券与日期，以及任何限制；20 至 4000 字。"
                onChange={(event) => {
                  setReviewNote(event.target.value);
                  setReviewConfirmed(false);
                }}
              />
            </Field>
            <label className="checkbox assumption">
              <input
                type="checkbox"
                checked={reviewConfirmed}
                onChange={(event) => setReviewConfirmed(event.target.checked)}
              />
              <span>
                我已逐项核对上述来源与事实，确认本次人工审查。文件指纹与导入成功不代替事实核验。
              </span>
            </label>
            <Button
              disabled={busy || reading || !reviewReady}
              onClick={async () => {
                const value = await post(
                  `/evidence-packs/${encodeURIComponent(packId)}/review`,
                  {
                    contracts: Object.fromEntries(
                      normalizationContracts.map(([key]) => [key, checks[key]]),
                    ),
                    source_review_confirmed: true,
                    review_note: reviewNote,
                  },
                  "人工来源审查已保存；尚未自动生成或采用快照。",
                );
                if (value) {
                  resetReview();
                  await read(
                    `/evidence-packs/${encodeURIComponent(packId)}`,
                    setPackDoc,
                  );
                }
              }}
            >
              登记这一次本机人工审查
            </Button>
          </div>
        )}
        {!packDoc && (
          <p className="small muted">
            导入完成后，在上方“用于核验的证据包”选择版本，即可查看完整来源与事实。
          </p>
        )}
      </Panel>
    </>
  );
}
