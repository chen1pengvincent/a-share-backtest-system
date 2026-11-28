import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { api, downloadJSON } from "./api.js";
import {
  createAIStatusActions,
  credentialSaveBlockReason,
} from "./ai-status.js";
import {
  formatTime,
  isActive,
  isSuccessful,
  parseObject,
  statusLabels,
} from "./contracts.js";
import { JsonFieldHelp, TermHelp, TermLabel } from "./Terminology.jsx";

export const authorizedStrategyExample =
  "用合成证券测试，收盘价高于20日均线时目标仓位50%，否则空仓；下一交易日开盘执行，只做多，不融资。";
const credentialProbe =
  '仅作合成连接测试。请只输出JSON：{"synthetic_connection_test":true}';

function AIPanel({ title, children }) {
  return (
    <section className="panel ai-panel">
      <div className="panel-head">
        <h2>
          <TermLabel termId="ai">{title}</TermLabel>
        </h2>
        <span className="eyebrow">DEEPSEEK · 仅手动提交</span>
      </div>
      {children}
    </section>
  );
}
function AIField({ label, termId, children, hint }) {
  const id = useId();
  return (
    <div className="field">
      <div className="field-caption">
        <label htmlFor={id}>{label}</label>
        <TermHelp termId={termId} label={label} />
      </div>
      {React.cloneElement(children, { id })}
      {hint && <small>{hint}</small>}
    </div>
  );
}
function AIMessage({ children, error = false }) {
  return (
    <div
      className={`help ${error ? "danger" : ""}`}
      role={error ? "alert" : undefined}
    >
      <div>
        {children}
        <TermHelp termId={error ? "failure" : "ai"} />
      </div>
    </div>
  );
}
function AIRaw({ value, title = "查看完整本机记录" }) {
  return (
    <details className="details">
      <summary>{title}</summary>
      <JsonFieldHelp value={value} />
      <pre className="json-output" tabIndex={0}>
        {JSON.stringify(value, null, 2)}
      </pre>
      <button
        type="button"
        className="button text"
        onClick={() => downloadJSON(`ai-${value?.id || "record"}.json`, value)}
      >
        导出这份 JSON
      </button>
    </details>
  );
}

function useAIStatus(tasks = []) {
  const [status, setStatus] = useState(null);
  const [error, setError] = useState("");
  const [reading, setReading] = useState(false);
  const [actions] = useState(() => createAIStatusActions(api));
  const latest = useRef(0);
  const load = useCallback(async (action) => {
    const requestId = ++latest.current;
    setReading(true);
    try {
      const value = await action();
      if (requestId === latest.current) {
        setStatus(value);
        setError("");
      }
    } catch (err) {
      if (requestId === latest.current) {
        setError(err.message);
        setStatus(null);
      }
    } finally {
      if (requestId === latest.current) setReading(false);
    }
  }, []);
  const refresh = useCallback(() => load(actions.refresh), [actions, load]);
  const check = useCallback(() => load(actions.check), [actions, load]);
  const fingerprint = tasks
    .filter((task) => ["ai", "ai_credential"].includes(task.kind))
    .map((task) => `${task.id}:${task.status}`)
    .join("|");
  useEffect(() => {
    refresh();
  }, [fingerprint, refresh]);
  return { status, error, reading, refresh, check };
}

export function AIBudget({ status, compact = false }) {
  const budget = status?.budget;
  if (!budget)
    return (
      <AIMessage>
        {status?.reason ||
          "尚未读取本轮预算。没有可核验预算时不发送付费请求，本地功能仍可使用。"}
      </AIMessage>
    );
  return (
    <>
      <p className="small muted">
        <TermLabel termId="credentials">DeepSeek 凭据状态</TermLabel>：
        {status.key_configured === false
          ? "尚未配置"
          : status.key_configured === true
            ? status.key_readability_verified === true
              ? "本机读取已核验"
              : "存在凭据记录；读取权限和连接未核验"
            : "尚未核对"}
        。{status.reason}
      </p>
      <div className={`ai-budget ${compact ? "compact" : ""}`}>
        <div>
          <TermLabel termId="ai_request_count">本轮已计请求</TermLabel>
          <strong>
            {budget.request_count} / {budget.request_limit} 次
          </strong>
        </div>
        <div>
          <TermLabel termId="ai_cost">累计费用上界</TermLabel>
          <strong>{budget.charged_upper_bound_cny} 元</strong>
        </div>
        <div>
          <TermLabel termId="ai_cost">剩余费用额度</TermLabel>
          <strong>{budget.remaining_cny} 元</strong>
        </div>
        <div>
          <TermLabel termId="ai_reservation">每次最保守预留</TermLabel>
          <strong>{budget.per_request_reservation_cny} 元</strong>
        </div>
      </div>
      <p className="small muted">
        {budget.accounting} 本轮总上限 {budget.budget_cny}{" "}
        元，重启、重试和切换工作区都不会清零。
        {budget.closed
          ? "本轮授权已关闭。"
          : "仅限明确手动提交，不是永久无人值守授权。"}
      </p>
      {!compact && (
        <AIRaw value={budget} title="查看本轮每次请求与费用上界记录" />
      )}
    </>
  );
}

function AITask({ task, busy, post, viewTask }) {
  if (!task) return null;
  return (
    <div className="ai-task">
      <div>
        <b>
          当前 AI 任务 · {statusLabels[task.status] || task.status || "已提交"}
        </b>
        <p className="mono small">{task.id}</p>
        {task.error && (
          <AIMessage error>
            {typeof task.error === "string"
              ? task.error
              : task.error.message || "任务未完成，请查看完整记录。"}
          </AIMessage>
        )}
      </div>
      <div className="actions">
        {viewTask && (
          <button
            type="button"
            className="button secondary"
            onClick={() => viewTask(task.id)}
          >
            查看任务记录
          </button>
        )}
        {isActive(task.status) && (
          <button
            type="button"
            className="button danger"
            disabled={busy}
            onClick={() =>
              post(
                `/tasks/${encodeURIComponent(task.id)}/cancel`,
                {},
                "取消请求已提交；已发生的请求和费用记录保留。",
              )
            }
          >
            取消 AI 任务
          </button>
        )}
      </div>
    </div>
  );
}

export function AISettings({ state, busy, post, viewTask }) {
  const { status, error, reading, check } = useAIStatus(state.tasks);
  const [keyValue, setKeyValue] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [submitted, setSubmitted] = useState(null);
  const saveBlockReason = credentialSaveBlockReason({
    busy,
    reading,
    hasKey: Boolean(keyValue.trim()),
    confirmed,
    status,
  });
  const task =
    state.tasks.find((item) => item.id === submitted?.task_id) ||
    (submitted ? { id: submitted.task_id, status: submitted.status } : null);
  return (
    <AIPanel title="DeepSeek 连接与本轮预算">
      <p className="body-copy">
        中文策略草稿和内置合成结果解释可手动发送到
        DeepSeek。没有密钥、预算受阻或服务不可用时，本地策略、回测和术语表仍可继续使用。
      </p>
      {error && <AIMessage error>{error}</AIMessage>}
      <AIBudget status={status} />
      <button
        type="button"
        className="button text"
        disabled={reading || busy}
        onClick={check}
      >
        手动核验预算与凭据状态
      </button>
      <p className="small muted">
        仅在点击后核验本机预算与凭据记录，可能出现 macOS 钥匙串确认；不会调用
        DeepSeek，也不产生付费请求。
      </p>
      <form
        onSubmit={async (event) => {
          event.preventDefault();
          if (!confirmed) return;
          const candidate = keyValue;
          setKeyValue("");
          setConfirmed(false);
          const result = await post(
            "/credentials/deepseek",
            { key: candidate },
            "候选凭据已送入本机合成连接校验；通过后才替换原凭据，结果以任务记录为准。",
          );
          if (result) setSubmitted(result);
        }}
      >
        <AIField
          label="DeepSeek API Key"
          termId="credentials"
          hint="仅发送给当前本地服务并存入 macOS 钥匙串；网页不持久保存。连接失败保留原凭据。请直接在此输入，不要发到聊天。"
        >
          <input
            type="password"
            autoComplete="off"
            spellCheck={false}
            required
            minLength={8}
            maxLength={512}
            value={keyValue}
            onChange={(event) => {
              setKeyValue(event.target.value);
              setConfirmed(false);
            }}
          />
        </AIField>
        <div className="ai-send-preview">
          <h3>配置后将发送的固定合成连接测试</h3>
          <pre>{credentialProbe}</pre>
          <p className="small muted">
            目的地为 DeepSeek
            官方接口；此步骤会进行一次付费连接测试，占用本轮次数和费用预算。它不代表
            AI 草稿或解释功能已经通过验收。
          </p>
        </div>
        <label className="checkbox assumption">
          <input
            type="checkbox"
            checked={confirmed}
            onChange={(event) => setConfirmed(event.target.checked)}
          />
          <span>
            已核对上述用途、测试文字与费用，确认保存候选 Key
            并执行一次连接测试。
          </span>
        </label>
        {saveBlockReason && (
          <p className="small muted" role="status">
            {saveBlockReason}
          </p>
        )}
        <button
          type="submit"
          className="button primary"
          disabled={Boolean(saveBlockReason)}
        >
          保存候选 Key 并验证连接
        </button>
      </form>
      <AITask task={task} busy={busy} post={post} viewTask={viewTask} />
    </AIPanel>
  );
}

export function AIWorkbench({
  purpose,
  state,
  busy,
  post,
  viewTask,
  runId,
  eligible = true,
  onUse,
}) {
  const {
    status,
    error: statusError,
    reading,
    check,
  } = useAIStatus(state.tasks);
  const [text, setText] = useState("");
  const [preview, setPreview] = useState(null);
  const [confirmed, setConfirmed] = useState(false);
  const [submitted, setSubmitted] = useState(null);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const loaded = useRef(null);
  const task =
    state.tasks.find((item) => item.id === submitted?.task_id) ||
    (submitted ? { id: submitted.task_id, status: submitted.status } : null);
  const active = isActive(task?.status);
  const retryable =
    ["failed", "blocked", "interrupted", "cancelled"].includes(task?.status) &&
    (task?.payload?.manual_retry_count || 0) < 2;
  const draftMode = purpose === "strategy_draft";
  const invalidate = () => {
    setPreview(null);
    setConfirmed(false);
    setError("");
  };
  const makePreview = async () => {
    setError("");
    setConfirmed(false);
    setResult(null);
    setSubmitted(null);
    loaded.current = null;
    const value = await post(
      "/ai/previews",
      draftMode ? { purpose, text } : { purpose, run_id: runId },
      "本机外发预览已生成，尚未调用 DeepSeek。请检查下方完整内容。",
    );
    if (value) setPreview(value);
  };
  useEffect(() => {
    if (
      !isSuccessful(task?.status) ||
      !task?.result?.id ||
      loaded.current === task.result.id
    )
      return;
    let alive = true;
    const id = task.result.id;
    loaded.current = id;
    api(`/ai/results/${encodeURIComponent(id)}`)
      .then((value) => {
        if (alive) setResult(value);
      })
      .catch((err) => {
        if (alive) {
          setError(err.message);
          loaded.current = null;
        }
      });
    return () => {
      alive = false;
    };
  }, [task?.status, task?.result?.id]);
  return (
    <div className="ai-workbench">
      <AIMessage>
        仅向 DeepSeek
        发送下面明确提交的策略文字或本机生成的合成指标摘要。不会自动读取真实资料、整个工作区或运行模型代码；每次发送都计入本轮预算。
      </AIMessage>
      {statusError && <AIMessage error>{statusError}</AIMessage>}
      <AIBudget status={status} compact />
      {draftMode && (
        <>
          <AIField
            label="明确提交给 DeepSeek 的中文策略"
            termId="chinese_draft"
            hint="只填写本次愿意外发的策略文字。此处不会从其他页面自动拼入资料。"
          >
            <textarea
              rows={5}
              maxLength={4000}
              value={text}
              disabled={busy || active}
              onChange={(event) => {
                setText(event.target.value);
                invalidate();
              }}
              placeholder="先写清买入、退出、仓位与时点；未指定的证券会保留为歧义。"
            />
          </AIField>
          <button
            type="button"
            className="button text"
            disabled={busy || active}
            onClick={() => {
              setText(authorizedStrategyExample);
              invalidate();
            }}
          >
            填入本轮已授权的合成测试样例
          </button>
        </>
      )}
      {!eligible && (
        <AIMessage>
          当前记录不具备本轮外发资格。仅支持内置合成快照生成的独立账户回测，真实或未核验资料不可发送。
        </AIMessage>
      )}
      <div className="actions">
        <button
          type="button"
          className="button secondary"
          disabled={
            busy || active || !eligible || (draftMode ? !text.trim() : !runId)
          }
          onClick={makePreview}
        >
          {submitted ? "重新生成本机外发预览" : "生成本机外发预览"}
        </button>
        <button
          type="button"
          className="button text"
          disabled={busy || reading}
          onClick={check}
        >
          手动核验预算与凭据状态
        </button>
      </div>
      <p className="small muted">
        手动核验可能出现 macOS 钥匙串确认；只核验本机状态，不会调用 DeepSeek
        或产生付费请求。
      </p>
      {preview && (
        <div className="ai-send-preview">
          <h3>
            <TermLabel termId="ai_preview">确认本次外发内容</TermLabel>
          </h3>
          <p>{preview.notice}</p>
          <p>
            <b>用途：</b>
            {draftMode ? "中文策略草稿" : "已有合成结果解释"} · <b>目的地：</b>
            DeepSeek 官方接口
          </p>
          <p>
            <TermLabel termId="ai_reservation">本次最保守预留</TermLabel>：
            {preview.per_request_reservation_cny} 元。最多输出 2,048
            tokens；实际请求前后端会重新核验价格与总预算。
          </p>
          {preview.messages?.map((message, index) => (
            <div className="ai-message-preview" key={index}>
              <strong>
                {message.role === "system"
                  ? "固定任务说明（完整）"
                  : message.role === "user"
                    ? "本次提交内容（完整）"
                    : message.role}
              </strong>
              <pre>{message.content}</pre>
            </div>
          ))}
          <AIRaw value={preview} title="查看可复制的完整预览记录与内容指纹" />
          <label className="checkbox assumption">
            <input
              type="checkbox"
              checked={confirmed}
              disabled={busy || active || (Boolean(submitted) && !retryable)}
              onChange={(event) => setConfirmed(event.target.checked)}
            />
            <span>已核对完整待发送内容、用途和费用，确认仅发送本次预览。</span>
          </label>
          <button
            type="button"
            className="button primary"
            disabled={
              busy ||
              !confirmed ||
              (Boolean(submitted) && !retryable) ||
              !status?.enabled ||
              !eligible
            }
            onClick={async () => {
              const value = await post(
                retryable
                  ? `/tasks/${encodeURIComponent(task.id)}/retry`
                  : "/ai/submit",
                retryable
                  ? {}
                  : { preview_id: preview.id, external_send_confirmed: true },
                retryable
                  ? "本次人工重试已入队，将另计一次请求与费用；不会自动连续重试。"
                  : "AI 请求已入队；不会自动重试或采用策略。",
              );
              if (value) {
                setSubmitted(value);
                setConfirmed(false);
              }
            }}
          >
            {retryable
              ? "确认重试此 AI 请求（另计次数与费用）"
              : "确认发送本次预览"}
          </button>
          {retryable && (
            <p className="small muted">
              同一内容最多明确手动重试两次。请先核对上方原预览与当前预算；重试不会取消已计费用。
            </p>
          )}
          {!status?.enabled && (
            <p className="small muted">
              当前没有可用付费授权或预算；预览可离线核对，发送仍由服务端阻断。
            </p>
          )}
        </div>
      )}
      <AITask task={task} busy={busy} post={post} viewTask={viewTask} />
      {error && <AIMessage error>{error}</AIMessage>}
      {result && (
        <AIResult
          key={result.id}
          value={result}
          busy={busy}
          post={post}
          onUse={onUse}
        />
      )}
    </div>
  );
}

const draftLabels = {
  buy: "买入",
  exit: "退出",
  position: "仓位",
  parameters: "参数",
  signal_time: "信号时点",
  execution_time: "成交时点",
  price_basis: "价格口径",
  positive_example: "正例",
  negative_example: "反例",
  boundary_example: "边界样例",
};

export function AIResult({ value, busy, post, onUse }) {
  const [edited, setEdited] = useState(
    JSON.stringify(value.suggested_spec || { strategy: {} }, null, 2),
  );
  const [checked, setChecked] = useState(false);
  const [revised, setRevised] = useState(null);
  const [error, setError] = useState("");
  const explanation =
    value.kind === "ai_explanation" || Array.isArray(value.observations);
  return (
    <div className="ai-result">
      <h3>
        {explanation ? "已核对数值的合成结果解释" : "AI 草稿 · 待人工核对"}
      </h3>
      <p className="small muted">
        模型 {value.model || "未报告"} · 保存于 {formatTime(value.created_at)} ·
        请求记录 {value.ai_attempt_id || "未报告"}
      </p>
      {explanation ? (
        <>
          <p>{value.wording}</p>
          <div className="ai-observations">
            {value.observations.map((observation) => (
              <article key={observation.metric}>
                <h4>
                  <TermLabel>{observation.name}</TermLabel>
                </h4>
                <strong>
                  {observation.value === null ? "不可计算" : observation.value}
                </strong>
                <p>{observation.explanation}</p>
                <small>
                  原始来源：{observation.source_path}
                  。此处保留原值；比例转为百分比需乘 100。
                </small>
              </article>
            ))}
          </div>
          {value.limitations?.map((item, index) => (
            <p className="small muted" key={index}>
              {item}
            </p>
          ))}
        </>
      ) : (
        <>
          {value.text && <blockquote>{value.text}</blockquote>}
          <dl className="preview-list">
            {Object.entries(value.preview || {}).map(([key, content]) => (
              <div key={key}>
                <dt>
                  <TermLabel termId="draft_conditions">
                    {draftLabels[key] || key}
                  </TermLabel>
                </dt>
                <dd>
                  {typeof content === "string"
                    ? content
                    : JSON.stringify(content)}
                </dd>
              </div>
            ))}
          </dl>
          {value.semantic_review_required && (
            <AIMessage>{value.semantic_review_required}</AIMessage>
          )}
          {(value.unresolved || []).length > 0 && (
            <AIMessage error>
              <b>仍有待明确条件：</b>
              <ul>
                {value.unresolved.map((item, index) => (
                  <li key={index}>{item}</li>
                ))}
              </ul>
            </AIMessage>
          )}
          {onUse ? (
            <>
              <AIField
                label="本机人工修订的声明式规格（JSON）"
                termId="strategy_spec"
                hint="修订留在本机，不再次发给模型。只允许声明式策略，不能把模型代码粘入执行；未明确证券时请先填写合成身份与权重。"
              >
                <textarea
                  className="code-editor"
                  rows={12}
                  value={edited}
                  onChange={(event) => {
                    setEdited(event.target.value);
                    setChecked(false);
                    setRevised(null);
                  }}
                />
              </AIField>
              <JsonFieldHelp text={edited} />
              <label className="checkbox assumption">
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={(event) => setChecked(event.target.checked)}
                />
                <span>
                  已逐项核对原文、买入、退出、证券、仓位、参数、时点和正反例，确认本次人工修订。
                </span>
              </label>
              {error && <AIMessage error>{error}</AIMessage>}
              <button
                type="button"
                className="button secondary"
                disabled={busy || !checked}
                onClick={async () => {
                  setError("");
                  try {
                    const result = await post(
                      `/strategy-drafts/${encodeURIComponent(value.id)}/resolve`,
                      {
                        spec: parseObject(edited, "人工修订规格"),
                        semantics_confirmed: true,
                      },
                      "人工修订已另存为本地草稿，尚未创建策略或执行回测。",
                    );
                    if (result) setRevised(result);
                  } catch (err) {
                    setError(err.message);
                  }
                }}
              >
                校验并保存人工修订草稿
              </button>
              {revised && (
                <div className="actions">
                  <span>本地修订校验通过。保存新策略仍需下一步。</span>
                  <button
                    type="button"
                    className="button primary"
                    disabled={!checked || busy}
                    onClick={() => onUse(revised, value.text || "")}
                  >
                    载入为待保存策略
                  </button>
                </div>
              )}
            </>
          ) : (
            <AIMessage>
              此记录可复查。需要修订并保存为策略时，请从“策略编辑 → 中文经验 →
              DeepSeek”读取草稿，不会在任务详情自动采用。
            </AIMessage>
          )}
        </>
      )}
      <AIRaw value={value} />
    </div>
  );
}

export function AIStoredResult({ task, busy, post }) {
  const [value, setValue] = useState(null);
  const [error, setError] = useState("");
  const [reading, setReading] = useState(false);
  if (!task.result?.id) return null;
  return (
    <div className="ai-stored-result">
      <button
        type="button"
        className="button secondary"
        disabled={reading}
        onClick={async () => {
          setReading(true);
          setError("");
          try {
            setValue(
              await api(`/ai/results/${encodeURIComponent(task.result.id)}`),
            );
          } catch (err) {
            setError(err.message);
          } finally {
            setReading(false);
          }
        }}
      >
        读取已保存的 AI 输出（不调用模型）
      </button>
      {error && <AIMessage error>{error}</AIMessage>}
      {value && (
        <AIResult key={value.id} value={value} busy={busy} post={post} />
      )}
    </div>
  );
}

export function AISavedDrafts({ state, busy, post, onUse }) {
  const [draft, setDraft] = useState(null);
  const [error, setError] = useState("");
  const [reading, setReading] = useState(false);
  const tasks = state.tasks.filter(
    (task) =>
      task.kind === "ai" &&
      task.result?.purpose === "strategy_draft" &&
      task.result.id,
  );
  if (!tasks.length) return null;
  return (
    <details className="details">
      <summary>读取历史 AI 草稿（仅本机，不调用模型）</summary>
      <div className="ai-saved-drafts">
        {tasks.map((task) => (
          <button
            type="button"
            className="button secondary"
            key={task.id}
            disabled={reading || busy}
            onClick={async () => {
              setReading(true);
              setError("");
              try {
                setDraft(
                  await api(
                    `/ai/results/${encodeURIComponent(task.result.id)}`,
                  ),
                );
              } catch (err) {
                setError(err.message);
              } finally {
                setReading(false);
              }
            }}
          >
            {formatTime(task.created_at)} · {task.id.slice(-8)}
          </button>
        ))}
      </div>
      {error && <AIMessage error>{error}</AIMessage>}
      {draft && (
        <AIResult
          key={draft.id}
          value={draft}
          busy={busy}
          post={post}
          onUse={onUse}
        />
      )}
    </details>
  );
}
