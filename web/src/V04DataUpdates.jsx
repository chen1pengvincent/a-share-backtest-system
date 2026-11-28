import React, { useEffect, useState } from "react";
import { api, downloadJSON } from "./api.js";

const list = (value) => (Array.isArray(value) ? value : []);
const short = (value) =>
  !value
    ? "—"
    : value.length > 26
      ? `${value.slice(0, 10)}…${value.slice(-10)}`
      : value;
const pretty = (value) => JSON.stringify(value, null, 2);
const terminal = new Set([
  "succeeded",
  "completed",
  "failed",
  "blocked",
  "cancelled",
  "interrupted",
]);
const statusText = (value) =>
  ({
    queued: "排队中",
    running: "运行中",
    succeeded: "任务结束",
    completed: "更新完成",
    partial: "部分资料已保存",
    blocked: "已阻断",
    failed: "失败",
    cancelled: "已取消",
    interrupted: "已中断",
  })[value] ||
  value ||
  "—";
const purposeText = (value) =>
  value === "opening"
    ? "核验已冻结指令的开盘"
    : value === "signal"
      ? "收盘后信号资料"
      : value || "—";
const gapText = (gap) => {
  if (gap.code === "field_missing")
    return `缺少${{ rule: "适用的交易规则", next_session: "下一交易日依据", st: "风险警示状态", suspended: "停牌状态", circ_mv: "流通市值", limit_up: "涨停价格", limit_down: "跌停价格" }[gap.field] || "所需字段"}`;
  return (
    {
      effective_rule_or_corporate_coverage_missing:
        "缺少当前适用规则或公司行动覆盖依据",
      new_corporate_announcement_requires_review:
        "出现新的公司行动公告，需要核对",
      corporate_scan_window_exceeds_request_budget:
        "公告核查范围超过本次请求预算",
      request_budget_exhausted: "累计请求已达上限，尚有资料未取得",
      daily_missing: "部分日期没有日行情",
      adj_factor_missing: "部分日期没有复权依据",
      history_calendar_insufficient: "可核验交易日不足所选历史窗口",
      calendar_range_incomplete: "交易日历返回范围不完整",
      calendar_market_mismatch: "交易日历与证券市场不一致",
      security_identity_unverified: "证券身份尚未核验",
      membership_unverified: "证券在研究范围内的资格尚未核验",
      daily_basic_close_conflict: "两项资料中的收盘价不一致",
      daily_suspension_conflict: "行情和停牌资料相互冲突",
      invalid_or_missing_number: "部分数值缺失或不合法",
      ohlc_conflict: "开盘、最高、最低和收盘价格关系有冲突",
      normalization_blocked: "资料整理未通过核验",
      cancelled: "更新已取消，已取得原件仍保留",
    }[gap.code] || "存在尚未核验的资料项目，请查看原件依据"
  );
};

export function V04DataUpdates({
  datasets,
  task,
  onTask,
  onSaved,
  onUseDataset,
}) {
  const [state, setState] = useState({ configs: [], runs: [] });
  const [form, setForm] = useState({
    name: "",
    source_family: "",
    seed_dataset_id: "",
    history_sessions: 80,
    max_requests: 20,
    refresh_time: "20:30",
  });
  const [seed, setSeed] = useState(null),
    [selected, setSelected] = useState([]),
    [codes, setCodes] = useState({});
  const [seedSearch, setSeedSearch] = useState(""),
    [seedPage, setSeedPage] = useState(0);
  const [configId, setConfigId] = useState(""),
    [date, setDate] = useState(""),
    [purpose, setPurpose] = useState("signal");
  const [activeTaskId, setActiveTaskId] = useState(""),
    [busy, setBusy] = useState(false),
    [seedBusy, setSeedBusy] = useState(false);
  const [message, setMessage] = useState(""),
    [error, setError] = useState("");
  const configs = list(state.configs).map((row) => ({
      ...row,
      ...(row.definition || {}),
    })),
    runs = list(state.runs);
  const seedRows = list(seed?.securities).filter((row) =>
    [row.name, row.security_id, row.provider_code].some((value) =>
      String(value || "")
        .toLowerCase()
        .includes(seedSearch.trim().toLowerCase()),
    ),
  );
  const pageSize = 40,
    pageCount = Math.max(1, Math.ceil(seedRows.length / pageSize));
  const currentPage = Math.min(seedPage, pageCount - 1);
  const visibleSeedRows = seedRows.slice(
    currentPage * pageSize,
    (currentPage + 1) * pageSize,
  );
  const activeTask =
    task &&
    (task.id === activeTaskId ||
      configs.some((row) => row.id === task.payload?.config_id))
      ? task
      : null;
  const refresh = async () => {
    const value = await api("/v04/data-updates");
    setState(value);
    return value;
  };
  useEffect(() => {
    let alive = true;
    api("/v04/data-updates")
      .then((value) => {
        if (alive) setState(value);
      })
      .catch((error) => {
        if (alive) setError(error.message);
      });
    return () => {
      alive = false;
    };
  }, []);
  useEffect(() => {
    if (!activeTask?.id || !terminal.has(activeTask.status)) return;
    let alive = true;
    api("/v04/data-updates")
      .then((value) => {
        if (alive) setState(value);
      })
      .catch((error) => {
        if (alive) setError(error.message);
      });
    return () => {
      alive = false;
    };
  }, [activeTask?.id, activeTask?.status]);
  useEffect(() => {
    let alive = true;
    setSeed(null);
    setSelected([]);
    setCodes({});
    setSeedSearch("");
    setSeedPage(0);
    if (!form.seed_dataset_id) {
      setSeedBusy(false);
      return () => {
        alive = false;
      };
    }
    setSeedBusy(true);
    api(
      `/v04/data-updates/seed?dataset_id=${encodeURIComponent(form.seed_dataset_id)}`,
    )
      .then((value) => {
        if (!alive) return;
        setSeed(value);
        setCodes(
          Object.fromEntries(
            list(value.securities).map((row) => [
              row.security_id,
              row.provider_code || "",
            ]),
          ),
        );
      })
      .catch((error) => {
        if (alive) setError(error.message);
      })
      .finally(() => {
        if (alive) setSeedBusy(false);
      });
    return () => {
      alive = false;
    };
  }, [form.seed_dataset_id]);
  const act = async (operation, success) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const result = await operation();
      await refresh();
      if (success)
        setMessage(typeof success === "function" ? success(result) : success);
      return result;
    } catch (error) {
      setError(error.message);
      return null;
    } finally {
      setBusy(false);
    }
  };
  const chosenConfig = configs.find((row) => row.id === configId);
  const update = (key, value) => setForm((old) => ({ ...old, [key]: value }));
  const useSeed = (id) => {
    const dataset = list(datasets).find((row) => row.id === id);
    setForm((old) => ({
      ...old,
      seed_dataset_id: id,
      source_family: old.source_family || dataset?.source_family || "",
    }));
    setError("");
  };
  return (
    <section className="panel v04-data-updates">
      <div className="panel-head">
        <h2>更新新版研究与每日计划使用的资料</h2>
        <button
          className="button secondary"
          disabled={busy}
          onClick={() => act(async () => null, "已刷新更新配置与保存记录。")}
        >
          刷新资料更新状态
        </button>
      </div>
      <p className="v04-note">
        先固定起始资料、证券映射和请求上限，再执行更新。每次保留新原件与取得时间，历史版本继续保留；今天取得的资料不会倒填为过去正式计划已知的输入。实际首次发布时间不明时，只记录本次观察到的可取得时间上界。
      </p>
      <p className="small muted">
        使用“连接与迁移”中已有的本机 Tushare 凭据；这里不填写或保存
        Token。保存配置不会自动联网、采用策略或启用账户。自动更新须在“每日计划与账户”绑定本配置并明确启用账户调度。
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
      <details className="v04-json">
        <summary>新建固定范围的更新配置</summary>
        <div className="v04-grid">
          <label className="field">
            <span>更新配置名称</span>
            <input
              value={form.name}
              onChange={(event) => update("name", event.target.value)}
            />
          </label>
          <label className="field">
            <span>这组持续更新资料的名称</span>
            <input
              value={form.source_family}
              onChange={(event) => update("source_family", event.target.value)}
            />
            <small>
              同一批持续更新的资料使用固定名称；账户会按此名称寻找对应版本。
            </small>
          </label>
          <label className="field">
            <span>已保存的起始资料版本</span>
            <select
              value={form.seed_dataset_id}
              onChange={(event) => useSeed(event.target.value)}
            >
              <option value="">请选择已核对的起始资料</option>
              {list(datasets).map((row) => (
                <option key={row.id} value={row.id}>
                  {row.name || row.id} · {short(row.id)}
                </option>
              ))}
            </select>
            <small>
              沿用其中已经登记的稳定证券身份与历史资料；已有映射仍须核对真实适用范围。
            </small>
          </label>
          <label className="field">
            <span>最多回看多少个交易日</span>
            <input
              type="number"
              min="1"
              max="120"
              value={form.history_sessions}
              onChange={(event) =>
                update("history_sessions", event.target.value)
              }
            />
          </label>
          <label className="field">
            <span>同日期、同用途的累计请求上限</span>
            <input
              type="number"
              min="1"
              max="500"
              value={form.max_requests}
              onChange={(event) => update("max_requests", event.target.value)}
            />
            <small>
              同一配置、日期和用途合并计数，技术重试不重置。失败或请求前已登记但中断的尝试也占用额度；达到上限时保留原件和原因，不静默扩量。
            </small>
          </label>
          <label className="field">
            <span>启用自动更新后的北京时间</span>
            <input
              type="time"
              min="15:00"
              max="21:29"
              value={form.refresh_time}
              onChange={(event) => update("refresh_time", event.target.value)}
            />
            <small>
              可选15:00—21:29；这里只保存时间，不会因此启用自动运行。
            </small>
          </label>
        </div>
        {seedBusy && <p role="status">正在读取起始资料中的证券身份与来源…</p>}
        {seed && (
          <>
            <h3>明确选择本配置更新的证券</h3>
            <p className="small muted">
              每一项都须手动勾选。供应商代码只从起始资料已有字段读取；空白或错误映射不会自动猜补。更换起始资料后必须重新选择。
            </p>
            <label className="field">
              <span>按证券名称、身份或代码查找</span>
              <input
                value={seedSearch}
                onChange={(event) => {
                  setSeedSearch(event.target.value);
                  setSeedPage(0);
                }}
              />
            </label>
            <p className="small muted">
              起始资料共 {list(seed.securities).length} 个证券，本次筛选{" "}
              {seedRows.length} 个；每页显示 {pageSize} 个，已勾选项跨页保留。
            </p>
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>纳入更新</th>
                    <th>证券名称</th>
                    <th>稳定身份</th>
                    <th>Tushare代码</th>
                    <th>已登记来源</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleSeedRows.map((row) => (
                    <tr key={row.security_id}>
                      <td>
                        <input
                          type="checkbox"
                          aria-label={`更新 ${row.name || row.security_id}`}
                          checked={selected.includes(row.security_id)}
                          onChange={(event) =>
                            setSelected((old) =>
                              event.target.checked
                                ? [...old, row.security_id]
                                : old.filter((id) => id !== row.security_id),
                            )
                          }
                        />
                      </td>
                      <td>{row.name || "—"}</td>
                      <td title={row.security_id}>{short(row.security_id)}</td>
                      <td>
                        <input
                          aria-label={`${row.name || row.security_id} 的 Tushare 代码`}
                          value={codes[row.security_id] || ""}
                          onChange={(event) =>
                            setCodes((old) => ({
                              ...old,
                              [row.security_id]: event.target.value,
                            }))
                          }
                          placeholder="例如 000001.SZ"
                        />
                      </td>
                      <td>
                        <details>
                          <summary>查看来源</summary>
                          <pre>{pretty(row.source_refs || [])}</pre>
                        </details>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="v04-actions">
              <button
                className="button secondary"
                disabled={currentPage <= 0}
                onClick={() => setSeedPage(currentPage - 1)}
              >
                上一页证券
              </button>
              <span>
                第 {currentPage + 1} / {pageCount} 页
              </span>
              <button
                className="button secondary"
                disabled={currentPage + 1 >= pageCount}
                onClick={() => setSeedPage(currentPage + 1)}
              >
                下一页证券
              </button>
            </div>
            {seed.notes && (
              <details>
                <summary>起始资料的映射说明</summary>
                <pre>
                  {typeof seed.notes === "string"
                    ? seed.notes
                    : pretty(seed.notes)}
                </pre>
              </details>
            )}
            <p>已明确选择 {selected.length} 个证券。</p>
          </>
        )}
        <button
          className="button secondary"
          disabled={
            busy ||
            seedBusy ||
            !seed ||
            !form.name.trim() ||
            !form.source_family.trim() ||
            !selected.length
          }
          onClick={() =>
            act(async () => {
              const history = Number(form.history_sessions),
                limit = Number(form.max_requests);
              if (!Number.isInteger(history) || history < 1 || history > 120)
                throw new Error("回看长度须为1至120个交易日。");
              if (!Number.isInteger(limit) || limit < 1 || limit > 500)
                throw new Error("累计请求上限须为1至500的整数。");
              if (
                !/^\d{2}:\d{2}$/.test(form.refresh_time) ||
                form.refresh_time < "15:00" ||
                form.refresh_time > "21:29"
              )
                throw new Error("自动更新时间须在北京时间15:00至21:29之间。");
              const mapping = Object.fromEntries(
                selected.map((id) => [id, (codes[id] || "").trim()]),
              );
              if (
                Object.values(mapping).some(
                  (code) => !/^\d{6}\.(SH|SZ)$/.test(code),
                )
              )
                throw new Error(
                  "请逐项核对所选证券的六位代码及.SH或.SZ后缀，不能留空或猜测。",
                );
              const result = await api("/v04/data-updates/configs", {
                ...form,
                name: form.name.trim(),
                source_family: form.source_family.trim(),
                history_sessions: history,
                max_requests: limit,
                security_map: mapping,
              });
              setConfigId(result.id);
              await onSaved?.();
              return result;
            }, "更新配置已保存为新版本，尚未因此联网或启用自动更新。")
          }
        >
          保存更新配置，不启用自动运行
        </button>
      </details>
      <h3>按已保存配置手动更新一次</h3>
      <div className="v04-grid">
        <label className="field">
          <span>采用的更新配置</span>
          <select
            value={configId}
            onChange={(event) => setConfigId(event.target.value)}
          >
            <option value="">请选择固定配置</option>
            {configs.map((row) => (
              <option key={row.id} value={row.id}>
                {row.name || row.id} · {short(row.id)}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>本次资料对应日期</span>
          <input
            type="date"
            value={date}
            onChange={(event) => setDate(event.target.value)}
          />
          <small>
            取得时刻由服务器记录；填写历史日期不会取得历史当时可得资格。
          </small>
        </label>
        <label className="field">
          <span>本次资料用途</span>
          <select
            value={purpose}
            onChange={(event) => setPurpose(event.target.value)}
          >
            <option value="signal">收盘后信号资料</option>
            <option value="opening">核验已冻结指令的开盘</option>
          </select>
        </label>
      </div>
      {chosenConfig && (
        <p className="v04-note">
          将按“{chosenConfig.name || chosenConfig.id}”更新{" "}
          {Object.keys(chosenConfig.security_map || {}).length} 个证券，最多回看{" "}
          {chosenConfig.history_sessions}{" "}
          个交易日；此配置在相同日期、相同用途下的累计请求上限为{" "}
          {chosenConfig.max_requests} 次，重试不重置。执行会联网读取 Tushare
          并保存原件。
        </p>
      )}
      <button
        className="button primary"
        disabled={
          busy ||
          !configId ||
          !date ||
          Boolean(activeTask && !terminal.has(activeTask.status))
        }
        onClick={() =>
          act(async () => {
            const result = await api("/v04/data-updates/run", {
              config_id: configId,
              date,
              purpose,
            });
            setActiveTaskId(
              result.id || result.task_id || result.task?.id || "",
            );
            onTask?.(result);
            return result;
          }, "资料更新任务已排队。请核对完成记录中的覆盖、缺口和时点资格；排队不代表资料已经更新。")
        }
      >
        按固定上限联网更新一次
      </button>
      {activeTask && (
        <div className="v04-inset">
          <p>
            当前更新任务：{statusText(activeTask.status)} ·{" "}
            {short(activeTask.id)}
          </p>
          {activeTask.message && (
            <p className="small muted">{activeTask.message}</p>
          )}
          {activeTask.error && (
            <p className="notice danger">
              {typeof activeTask.error === "string"
                ? activeTask.error
                : activeTask.error.message || pretty(activeTask.error)}
            </p>
          )}
          <div className="v04-actions">
            {["queued", "running"].includes(activeTask.status) && (
              <button
                className="button secondary"
                disabled={busy}
                onClick={() =>
                  act(async () => {
                    const result = await api(
                      `/tasks/${encodeURIComponent(activeTask.id)}/cancel`,
                      {},
                    );
                    onTask?.(result);
                  }, "取消请求已登记；已取得原件和失败原因仍会保留。")
                }
              >
                请求取消本次更新
              </button>
            )}
            {["failed", "blocked", "cancelled", "interrupted"].includes(
              activeTask.status,
            ) && (
              <button
                className="button secondary"
                disabled={busy}
                onClick={() =>
                  act(async () => {
                    const result = await api(
                      `/tasks/${encodeURIComponent(activeTask.id)}/retry`,
                      {},
                    );
                    setActiveTaskId(
                      result.id || result.task_id || result.task?.id || "",
                    );
                    onTask?.(result);
                  }, "已登记技术重试，原任务与失败记录保留；同配置、日期和用途的请求累计计数，不重置额度。")
                }
              >
                按原配置登记技术重试
              </button>
            )}
          </div>
          <details>
            <summary>任务与错误完整记录</summary>
            <pre>{pretty(activeTask)}</pre>
          </details>
        </div>
      )}
      <h3>已保存的更新结果</h3>
      <p className="small muted">
        任务结束、资料齐备、满足当天输入时点、账户产生有效计划分别核验。部分资料不会自动变成完整证明，更新也不会自动采用新策略。
      </p>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>日期与用途</th>
              <th>结果</th>
              <th>累计请求 / 上限</th>
              <th>取得／核验时间</th>
              <th>当天信号时点资格</th>
              <th>资料与缺口</th>
            </tr>
          </thead>
          <tbody>
            {[...runs]
              .sort((a, b) =>
                String(b.created_at || b.acquired_at || "").localeCompare(
                  String(a.created_at || a.acquired_at || ""),
                ),
              )
              .map((row, index) => (
                <tr key={row.id || index}>
                  <td>
                    {row.date}
                    <br />
                    <span className="small muted">
                      {purposeText(row.purpose)}
                    </span>
                  </td>
                  <td>
                    {statusText(row.status)}
                    {row.coverage && (
                      <p className="small muted">
                        目标 {row.coverage.expected_securities ?? "—"}{" "}
                        个证券；日行情 {row.coverage.daily_rows ?? "—"} /{" "}
                        {row.coverage.expected_daily_rows ?? "—"} 根
                      </p>
                    )}
                  </td>
                  <td>
                    {row.request_count ?? "—"} / {row.request_limit ?? "—"}
                  </td>
                  <td>
                    {row.acquired_at || "—"}
                    <br />
                    <span className="small muted">
                      {row.validated_at || "尚未核验"}
                    </span>
                  </td>
                  <td>
                    {row.formal_signal_eligible === true
                      ? "满足时点条件，仍须检查完整计划"
                      : row.formal_signal_eligible === false
                        ? "不具备，不能补写过去正式计划"
                        : "未核验"}
                  </td>
                  <td>
                    {list(row.gaps).length > 0 && (
                      <p className="small">
                        {[...new Set(list(row.gaps).map(gapText))]
                          .slice(0, 5)
                          .join("；")}
                        。共 {list(row.gaps).length} 项，完整范围与来源见下方。
                      </p>
                    )}
                    {row.dataset_id && (
                      <button
                        className="table-link"
                        onClick={() => onUseDataset?.(row.dataset_id)}
                      >
                        选择此资料用于研究
                      </button>
                    )}
                    <details>
                      <summary>覆盖、缺口与原件依据</summary>
                      <pre>{pretty(row)}</pre>
                    </details>
                  </td>
                </tr>
              ))}
          </tbody>
        </table>
      </div>
      {!runs.length && (
        <p className="small muted">
          尚无资料更新结果。保存配置后可明确执行一次更新。
        </p>
      )}
      <details className="v04-json">
        <summary>全部更新配置与记录</summary>
        <pre>{pretty(state)}</pre>
      </details>
      <button
        className="button secondary"
        disabled={busy}
        onClick={() => downloadJSON("v04-data-updates.json", state)}
      >
        导出全部资料更新记录
      </button>
    </section>
  );
}
