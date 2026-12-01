import React, { useEffect, useState } from "react";
import { api, downloadJSON } from "./api.js";
import { formatTime } from "./contracts.js";

const rows = (v) => (Array.isArray(v) ? v : []);
const text = (v) => (v === null || v === undefined ? "—" : String(v));
const configurations = (value) =>
  rows(value).map((row) => ({ ...row, ...(row.definition || {}) }));

export function V04Schedule({ accounts, datasets }) {
  const [state, setState] = useState(null);
  const [accountId, setAccountId] = useState("");
  const [family, setFamily] = useState("");
  const [updateConfigId, setUpdateConfigId] = useState("");
  const [updateConfigs, setUpdateConfigs] = useState([]);
  const [enabled, setEnabled] = useState(false);
  const [startDate, setStartDate] = useState("");
  const [signalEndDate, setSignalEndDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const families = [
    ...new Set([
      ...rows(datasets)
        .filter((r) => r.evidence_kind === "recorded" && r.source_family)
        .map((r) => r.source_family),
      ...rows(state?.schedules)
        .map((r) => r.source_family)
        .filter(Boolean),
      ...updateConfigs.map((r) => r.source_family).filter(Boolean),
    ]),
  ];
  const refresh = async () => {
    const [schedule, updates] = await Promise.all([
      api("/v04/schedule"),
      api("/v04/data-updates"),
    ]);
    setState(schedule);
    setUpdateConfigs(configurations(updates.configs));
  };
  useEffect(() => {
    let live = true;
    Promise.all([api("/v04/schedule"), api("/v04/data-updates")])
      .then(([schedule, updates]) => {
        if (live) {
          setState(schedule);
          setUpdateConfigs(configurations(updates.configs));
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, []);
  const act = async (fn, done) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const result = await fn();
      await refresh();
      setMessage(typeof done === "function" ? done(result) : done);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const account = rows(accounts).find(
    (r) => (r.account_id || r.id) === accountId,
  );
  const changeAccount = (id) => {
    setAccountId(id);
    const saved = rows(state?.schedules).find((s) => s.account_id === id);
    setFamily(saved?.source_family || "");
    setUpdateConfigId(saved?.update_config_id || "");
    setEnabled(saved?.enabled === true);
    setStartDate(saved?.start_date || "");
    setSignalEndDate(saved?.signal_end_date || "");
    setEndDate(saved?.end_date || "");
    setReason("");
  };
  const installed = state?.launchd?.installed === true;
  const monitorResult = {disabled:"没有启用的账户", checked:"已检查到期事项", waiting:"已登记等待原因",
    enqueued:"已登记到期任务"}[state?.monitor?.last_result];
  return (
    <section className="panel v04-schedule">
      <div className="panel-head">
        <h2>自动日常计划与本机后台运行</h2>
        <button
          className="button secondary"
          disabled={busy}
          onClick={() => act(async () => null, "已刷新调度状态。")}
        >
          刷新调度状态
        </button>
      </div>
      <p className="v04-note">
        自动运行使用明确绑定的资料来源，并按服务器真实时间检查。可选择只使用已登记资料，或绑定固定范围的更新配置后联网采集。历史重建与合成资料不能充作今后逐日模拟依据。缺资料、晚于截止或恢复后尚未重新确认时保留原因，不补发过期订单。
      </p>
      {error && (
        <p className="notice danger" role="alert">
          {error}
        </p>
      )}
      {message && (
        <p className="notice success" role="status">
          {message}
        </p>
      )}
      <div className="v04-grid">
        <label className="field">
          <span>配置自动运行的账户</span>
          <select
            value={accountId}
            onChange={(e) => changeAccount(e.target.value)}
          >
            <option value="">请选择账户</option>
            {rows(accounts).map((r) => (
              <option key={r.account_id || r.id} value={r.account_id || r.id}>
                {r.account_id || r.id} ·{" "}
                {r.mode === "live" ? "今后逐日模拟" : "历史回放"}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>每日采用的资料来源</span>
          <select
            value={family}
            onChange={(e) => {
              setFamily(e.target.value);
              if (
                updateConfigs.find((row) => row.id === updateConfigId)
                  ?.source_family !== e.target.value
              )
                setUpdateConfigId("");
            }}
          >
            <option value="">请选择已有资料或更新配置的来源</option>
            {families.map((v) => (
              <option key={v} value={v}>
                {v}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>自动更新所用的固定配置</span>
          <select
            value={updateConfigId}
            onChange={(event) => {
              const chosen = updateConfigs.find(
                (row) => row.id === event.target.value,
              );
              setUpdateConfigId(event.target.value);
              if (chosen) setFamily(chosen.source_family);
            }}
          >
            <option value="">只使用已登记资料，不自动联网更新</option>
            {updateConfigs.map((row) => (
              <option key={row.id} value={row.id}>
                {row.name || row.id} · {row.source_family} · {row.refresh_time}
              </option>
            ))}
          </select>
          <small>
            新配置在“全市场研究”的资料更新入口保存。选择后同步显示其固定来源，启用账户调度后才会自动采集。
          </small>
        </label>
        <label className="field">
          <span>账户调度</span>
          <select
            aria-label="账户调度"
            value={enabled ? "yes" : "no"}
            onChange={(e) => setEnabled(e.target.value === "yes")}
          >
            <option value="no">关闭</option>
            <option value="yes">启用</option>
          </select>
        </label>
        <label className="field">
          <span>从哪个日期开始（可留空）</span>
          <input
            type="date"
            value={startDate}
            onChange={(e) => setStartDate(e.target.value)}
          />
        </label>
        <label className="field">
          <span>最后生成新计划日（含当天，可留空）</span>
          <input
            type="date"
            min={startDate || undefined}
            max={endDate || undefined}
            value={signalEndDate}
            onChange={(e) => setSignalEndDate(e.target.value)}
          />
        </label>
        <label className="field">
          <span>最后处理旧计划日（含当天，可留空）</span>
          <input
            type="date"
            min={startDate || undefined}
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
          />
        </label>
        <label className="field wide">
          <span>变更原因</span>
          <input
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="记录本次启用、暂停或恢复后的重新确认"
          />
        </label>
      </div>
      <p className="v04-note">
        最后生成新计划日之后，只处理范围内的旧计划。最后处理旧计划日之后，全部自动处理停止，未完成的计划与待卖义务继续保留。两个日期都留空表示不设截止；只填写最后处理旧计划日时，新计划也截至该日。
      </p>
      {!families.length && (
        <p className="v04-note">
          当前没有已登记的当时原件来源，也没有资料更新配置。先在“全市场研究”保存明确来源和更新配置，再绑定此账户。
        </p>
      )}
      {account?.mode !== "live" && accountId && (
        <p className="v04-note">
          所选账户是历史回放账户；自动日常计划仅用于今后逐日模拟账户。
        </p>
      )}
      <div className="v04-actions">
        <button
          className="button primary"
          disabled={
            busy ||
            !accountId ||
            !reason.trim() ||
            !family ||
            (startDate && endDate && endDate < startDate) ||
            (signalEndDate &&
              (!endDate ||
                signalEndDate > endDate ||
                (startDate && signalEndDate < startDate))) ||
            account?.mode !== "live"
          }
          onClick={() =>
            act(
              () =>
                api(`/v04/accounts/${encodeURIComponent(accountId)}/schedule`, {
                  enabled,
                  source_family: family,
                  update_config_id: updateConfigId || null,
                  reason,
                  ...(startDate ? { start_date: startDate } : {}),
                  signal_end_date: signalEndDate || null,
                  end_date: endDate || null,
                }),
              enabled ? "已启用此账户的定时检查。服务运行期间，每 30 秒核对一次到期任务。" : "此账户已暂停定时检查。",
            )
          }
        >
          保存账户调度设置
        </button>
        <button
          className="button secondary"
          disabled={busy}
          onClick={() =>
            act(
              () => api("/v04/schedule/tick", {}),
              (r) =>
                "已按真实时间核对，登记 " + rows(r.enqueued).length + " 项到期任务。",
            )
          }
        >
          现在核对到期任务
        </button>
      </div>
      {state && <p>上次自动核对　{state.monitor?.checked_at ? formatTime(state.monitor.checked_at) : "尚无记录"}
        {state.monitor?.status === "failed" ? " · 检查失败，请查看调度记录。" : monitorResult && " · " + monitorResult}</p>}
      <h3>本机后台状态：{installed ? "已安装" : "未安装"}</h3>
      <p className="v04-note">
        工作台服务运行时，每 30 秒检查已启用账户。退出服务后，如需继续检查，可安装本机后台项，运行取决于电脑开机与系统权限。停止并移除后台项会同时暂停本工作区所有已启用账户的定时检查。
      </p>
      <div className="v04-actions">
        <button
          className="button secondary"
          disabled={busy}
          onClick={() =>
            act(
              () => api("/v04/schedule/template", {}),
              (r) => {
                downloadJSON("v04-local-schedule-template.json", r);
                return "已生成并导出本机后台配置，尚未因此安装。";
              },
            )
          }
        >
          生成后台配置供核对
        </button>
        <button
          className="button secondary"
          disabled={busy || installed}
          onClick={() =>
            act(
              () => api("/v04/schedule/activate", {}),
              result => {
                if (result.installed) return "本机后台已安装。";
                throw new Error(result.code === "schedule_not_confirmed" ? "请先明确启用至少一个账户的定时检查。" :
                  "本机后台安装未成功，请核对系统权限与已有后台项。诊断编号 " + result.code);
              },
            )
          }
        >
          安装并启用本机后台
        </button>
        <button
          className="button secondary"
          disabled={busy || !installed}
          onClick={() =>
            act(
              () => api("/v04/schedule/deactivate", {}),
              result => {
                if (result.removal_confirmed) return "所有账户的定时检查已暂停，本机后台已移除。";
                throw new Error("账户定时检查已暂停，系统尚未确认移除后台项。诊断编号 " + result.code);
              },
            )
          }
        >
          暂停所有定时账户并移除本机后台
        </button>
      </div>
      <h3>账户调度记录</h3>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>账户</th>
              <th>启用</th>
              <th>资料来源</th>
              <th>联网更新配置</th>
              <th>开始日期</th>
              <th>最后生成新计划日</th>
              <th>最后处理旧计划日</th>
              <th>恢复后需重新确认</th>
            </tr>
          </thead>
          <tbody>
            {rows(state?.schedules).map((s, i) => (
              <tr key={s.id || i}>
                <td>{s.account_id}</td>
                <td>{s.enabled ? "是" : "否"}</td>
                <td>{text(s.source_family)}</td>
                <td>
                  {s.update_config_id
                    ? updateConfigs.find((row) => row.id === s.update_config_id)
                        ?.name || s.update_config_id
                    : "只用已登记资料"}
                </td>
                <td>{text(s.start_date)}</td>
                <td>{s.signal_end_date || s.end_date || "不设截止"}</td>
                <td>{s.end_date || "不设截止"}</td>
                <td>{s.requires_reconfirmation ? "是" : "否"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <h3>失败、等待与提醒记录</h3>
      <p className="v04-note">
        提醒记录可以证明系统尝试通知，不能证明你已看到通知。未确认送达的记录仍保留在此。
      </p>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>记录</th>
              <th>账户</th>
              <th>日期 / 时间</th>
              <th>状态 / 原因</th>
            </tr>
          </thead>
          <tbody>
            {rows(state?.alerts)
              .slice(-30)
              .reverse()
              .map((s, i) => (
                <tr key={s.id || i}>
                  <td>{s.kind || s.code || "提醒"}</td>
                  <td>{text(s.account_id)}</td>
                  <td>{text(s.date || s.created_at || s.checked_at)}</td>
                  <td>{text(s.reason || s.message || s.status)}</td>
                </tr>
              ))}
          </tbody>
        </table>
      </div>
      <details className="v04-json">
        <summary>全部调度、后台与提醒送达记录</summary>
        <pre>{JSON.stringify(state, null, 2)}</pre>
      </details>
      <button
        className="button secondary"
        disabled={!state}
        onClick={() => downloadJSON("v04-schedule-evidence.json", state)}
      >
        导出全部调度记录
      </button>
    </section>
  );
}
