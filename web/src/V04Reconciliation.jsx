import React, { useState } from "react";
import { api } from "./api.js";

const lines = (value) =>
  value
    .split(/\r?\n/)
    .map((item) => item.trim())
    .filter(Boolean);

export function V04Reconciliation({ accountId, onSaved }) {
  const [baseline, setBaseline] = useState(null);
  const [adjustments, setAdjustments] = useState(
    JSON.stringify({ cash_delta: "0.00", receivables: [], lots: [] }, null, 2),
  );
  const [form, setForm] = useState({
    effective_date: "",
    affected_event_ids: "",
    reason: "",
    source_refs: "",
    reviewer: "",
    reference: "",
    conclusion: "",
  });
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [saved, setSaved] = useState(null);
  const act = async (fn) => {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (error) {
      setError(error.message);
    } finally {
      setBusy(false);
    }
  };
  const field = (key, label, hint, rows = 3) => (
    <label className="field" key={key}>
      <span>{label}</span>
      <textarea
        rows={rows}
        value={form[key]}
        onChange={(event) => setForm({ ...form, [key]: event.target.value })}
      />
      {hint && <small>{hint}</small>}
    </label>
  );
  return (
    <details className="v04-json">
      <summary>更正已发生错账</summary>
      <p className="v04-note">
        这会调整账户当前现金、已有应收或已有持仓批次，必须先明确暂停账户，并完成或取消所有有效挂单。系统会重新核对下方账户状态，追加更正事件，保留原成交与原账本记录；更正后仍保持暂停。恢复需在更正后另行安排，生效日期必须晚于更正日，原先预约不会自动恢复。
      </p>
      <p className="small muted">
        仅限已有依据并经独立复核的错账。不能用此入口新增成交批次、变更策略版本或补发订单。金额差额精确到分，股份差额须为整数；原始依据和复核记录由填写者负责核实。
      </p>
      {error && (
        <p className="notice danger" role="alert">
          {error}
        </p>
      )}
      {saved && (
        <p className="notice success" role="status">
          更正已追加到账本，账户保持暂停。重新更正前须再次载入当前账户状态。
        </p>
      )}
      <p>当前账户：{accountId || "请先选择账户"}</p>
      <button
        className="button secondary"
        disabled={busy || !accountId}
        onClick={() =>
          act(async () => {
            const account = await api(
              `/v04/accounts/${encodeURIComponent(accountId)}`,
            );
            if (!account.reconciliation_baseline)
              throw new Error(
                "服务器未提供可复核的更正前账户状态，请更新服务后重试。",
              );
            setBaseline(account.reconciliation_baseline);
            setSaved(null);
          })
        }
      >
        载入更正前的当前账户状态
      </button>
      {baseline && (
        <>
          <p className="small muted">
            已载入账本第 {baseline.revision}{" "}
            次记录。提交时若账户已经变化，会拒绝更正；请重新载入并核对。
          </p>
          <details>
            <summary>核对更正前现金、应收与持仓批次</summary>
            <pre>{JSON.stringify(baseline, null, 2)}</pre>
          </details>
        </>
      )}
      <label className="field">
        <span>更正生效日期</span>
        <input
          type="date"
          value={form.effective_date}
          onChange={(event) =>
            setForm({ ...form, effective_date: event.target.value })
          }
        />
        <small>
          须追加到当前业务日期，不能倒写已推进的账本；正式账户也不能提前更正未来账目。
        </small>
      </label>
      {field(
        "affected_event_ids",
        "已发生且受影响的本账户事件标识",
        "每行一个，须来自账户已保存的原始事件。",
      )}
      <label className="field">
        <span>逐项调整差额 JSON</span>
        <textarea
          className="code-editor"
          rows={10}
          value={adjustments}
          onChange={(event) => setAdjustments(event.target.value)}
        />
        <small>
          cash_delta 为现金差额；receivables 每项列出
          entitlement_event_id、original_amount_delta、remaining_amount_delta；lots
          每项列出
          lot_id、quantity_delta、cost_delta。留空数组表示该类不调整，不能把目标余额误写成差额。
        </small>
      </label>
      <div className="v04-grid">
        {field("reason", "错账原因及调整理由")}
        {field(
          "source_refs",
          "原始依据位置",
          "每行一个已核实的原件、凭证或来源引用。",
        )}
        {field(
          "reviewer",
          "独立复核者",
          "填写实际复核者，不以勾选框替代复核。",
          2,
        )}
        {field("reference", "独立复核记录位置")}
        {field("conclusion", "独立复核结论")}
      </div>
      <button
        className="button secondary"
        disabled={
          busy ||
          !accountId ||
          !baseline ||
          Object.values(form).some((value) => !value.trim()) ||
          !adjustments.trim()
        }
        onClick={() =>
          act(async () => {
            let parsed;
            try {
              parsed = JSON.parse(adjustments);
            } catch {
              throw new Error("逐项调整差额不是有效的 JSON，请检查后再提交。");
            }
            if (!parsed || typeof parsed !== "object" || Array.isArray(parsed))
              throw new Error("逐项调整差额须为 JSON 对象。");
            const result = await api(
              `/v04/accounts/${encodeURIComponent(accountId)}/reconcile`,
              {
                expected: baseline,
                adjustments: parsed,
                effective_date: form.effective_date,
                affected_event_ids: lines(form.affected_event_ids),
                reason: form.reason.trim(),
                evidence: {
                  source_refs: lines(form.source_refs),
                  independent_review: {
                    reviewer: form.reviewer.trim(),
                    reference: form.reference.trim(),
                    conclusion: form.conclusion.trim(),
                  },
                },
              },
            );
            setSaved(result);
            setBaseline(null);
            try {
              await onSaved?.();
            } catch {
              setError(
                "更正已保存，但账户显示刷新失败。请重新读取账户核对，勿为刷新而重复调整。",
              );
            }
          })
        }
      >
        提交已独立复核的错账更正
      </button>
      {saved && (
        <details>
          <summary>已保存的更正事件与账户结果</summary>
          <pre>{JSON.stringify(saved, null, 2)}</pre>
        </details>
      )}
    </details>
  );
}
