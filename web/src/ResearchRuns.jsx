import React, { useEffect, useRef, useState } from "react";
import { api } from "./api.js";
import { useResearchDraft } from "./useResearchDraft.js";
import { Observation, ResearchResult } from "./ResearchRunResult.jsx";
import "./ResearchRuns.css";

export const MODES = {
  factor: "单独研究因子",
  strategy: "单独回测策略",
  macro: "观察宏观时段",
  combo: "组合回测",
};
const ACTION = {
  factor: "运行单因子研究",
  strategy: "运行策略回测",
  macro: "保存本次观察",
  combo: "运行三组对照",
};
const ASSET = {
  factor: "factor",
  strategy: "strategy",
  macro: "macro-period",
  combo: "combo",
};
const TYPE_NAME = {
  factor: "因子",
  strategy: "策略",
  macro: "宏观时段",
  combo: "回测组合",
};
const DESCRIPTIONS = {
  factor: "比较高低组后续涨跌，查看每天的因子值和有效样本。",
  strategy: "按保存的策略版本运行，追查候选、订单与账户变化。",
  macro: "把同一时段的股票和指数放在一张图里，核对起止价格与累计涨跌。",
  combo:
    "同一份数据和费用下，分别观察基础策略、加入因子及再加入宏观时段的结果。",
};
export const labelVersion = (value) =>
  value
    ? value.name +
      " · " +
      (typeof value.version === "number"
        ? "第 " + value.version + " 版"
        : new Date(value.created_at || 0).getTime() > 0
          ? new Date(value.created_at).toLocaleString("zh-CN", {
              month: "2-digit",
              day: "2-digit",
              hour: "2-digit",
              minute: "2-digit",
            }) +
            " · " +
            value.id.slice(-8)
          : value.id.slice(-8))
    : "未选择";
export function Field({ title, children }) {
  return (
    <label className="rr-label">
      <span>{title}</span>
      {React.cloneElement(children, { "aria-label": title })}
    </label>
  );
}
const NEW = {
  asset_id: "",
  dataset_id: "",
  start: "",
  end: "",
  scope: "dataset",
  codes: [],
  indices: [],
  cash: "10000000",
  profile: "historical",
  question: "",
  hypothesis: "",
  groups: 5,
  horizon: 5,
  trainEnd: "",
  validationStart: "",
};

function PickStocks({ options, chosen, change }) {
  const [find, setFind] = useState("");
  const list = options.filter((s) =>
    [s.code, s.name, ...(s.aliases || [])]
      .join(" ")
      .toLowerCase()
      .includes(find.toLowerCase()),
  );
  return (
    <fieldset>
      <legend>选择股票（{chosen.length}）</legend>
      <input
        aria-label="查找股票"
        type="search"
        value={find}
        onChange={(e) => setFind(e.target.value)}
        placeholder="按代码或名称查找"
      />
      <div className="rr-picks">
        {list.slice(0, 100).map((s) => (
          <label key={s.code}>
            <input
              type="checkbox"
              checked={chosen.includes(s.code)}
              onChange={(e) =>
                change(
                  e.target.checked
                    ? [...chosen, s.code]
                    : chosen.filter((v) => v !== s.code),
                )
              }
            />
            {s.code} {s.name}
          </label>
        ))}
      </div>
      {list.length > 100 && <small>显示前 100 项，输入代码可缩小范围。</small>}
      {!list.length && <small>没有匹配的股票。</small>}
    </fieldset>
  );
}

function Runner({ type, assetId, datasetId, draftId, onNavigate }) {
  const [versions, setVersions] = useState([]),
    [options, setOptions] = useState(null),
    [form, setForm] = useState({
      ...NEW,
      asset_id: assetId || "",
      dataset_id: datasetId || "",
    });
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [preview, setPreview] = useState(null),
    [previewError, setPreviewError] = useState("");
  const [loaded, setLoaded] = useState(false),
    [previous, setPrevious] = useState(null);
  const [coverage, setCoverage] = useState(null);
  const draft = useResearchDraft("run", draftId);
  const selected = versions.find((v) => v.id === form.asset_id),
    req = useRef(0);
  const applicable = versions.filter(
    (v) => v.asset_type === ASSET[type] && v.source !== "legacy",
  );
  const set = (patch) => {
    setPrevious(null);
    const next = { ...form, ...patch };
    setForm(next);
    setError("");
    draft.stage({ ...next, type }, next.question || MODES[type], next.asset_id);
  };
  async function prepare(model) {
    const response = await api(
      "/research-runs/options" +
        (model.dataset_id
          ? "?dataset=" + encodeURIComponent(model.dataset_id)
          : ""),
    );
    const cal = response.calendar;
    return {
      opt: response,
      model: {
        ...model,
        dataset_id: response.dataset_id || "",
        start: model.start || cal[Math.max(0, cal.length - 61)] || "",
        end: model.end || cal.at(-1) || "",
        indices: model.indices || [],
      },
    };
  }
  async function recover(id) {
    const doc = await api("/research-assets/drafts/" + encodeURIComponent(id));
    if (doc.asset_type !== "run" || doc.editor.type !== type)
      throw new Error("这个草稿属于另一种研究方式。");
    const { model, opt } = await prepare({ ...NEW, ...doc.editor });
    setForm(model);
    setOptions(opt);
    draft.attach(doc);
    setPrevious(null);
  }
  useEffect(() => {
    let live = true;
    (async () => {
      const [assets, doc] = await Promise.all([
        api("/research-assets"),
        draftId
          ? api("/research-assets/drafts/" + encodeURIComponent(draftId))
          : null,
      ]);
      let model = {
        ...NEW,
        asset_id: assetId || "",
        dataset_id: datasetId || "",
      };
      if (doc && (doc.asset_type !== "run" || doc.editor.type !== type))
        throw new Error("草稿类型与当前研究方式不一致。");
      if (doc) model = { ...model, ...doc.editor };
      const { model: ready, opt } = await prepare(model);
      if (!live) return;
      setVersions(assets.versions);
      setOptions(opt);
      setForm(ready);
      if (doc) draft.attach(doc);
      const existing = assets.drafts.find(
        (d) => d.asset_type === "run" && d.base_id && d.base_id === assetId,
      );
      if (!doc && existing) setPrevious(existing);
      setLoaded(true);
    })().catch((e) => {
      if (live) {
        setError(e.message);
        setLoaded(true);
      }
    });
    return () => {
      live = false;
    };
  }, []);
  const updateDataset = async (id) => {
    const token = ++req.current;
    setBusy(true);
    try {
      const { opt, model } = await prepare({
        ...form,
        dataset_id: id,
        start: "",
        end: "",
        codes: [],
        indices: [],
      });
      if (token === req.current) {
        setOptions(opt);
        set(model);
      }
    } catch (e) {
      if (token === req.current) setError(e.message);
    } finally {
      if (token === req.current) setBusy(false);
    }
  };
  const macro = type === "macro";
  const allowRun =
    !!selected &&
    !!options?.dataset_id &&
    !busy &&
    (macro
      ? !!(form.codes.length || form.indices.length)
      : !!(form.start && form.end && form.question.trim()) &&
        (form.scope !== "subset" || form.codes.length > 0));
  useEffect(() => {
    let live = true;
    setPreview(null);
    setPreviewError("");
    if (
      !macro ||
      !selected ||
      !form.dataset_id ||
      (!form.codes.length && !form.indices.length)
    )
      return;
    const timer = setTimeout(
      () =>
        api("/research-runs/observation-preview", {
          asset_id: selected.id,
          dataset_id: form.dataset_id,
          codes: form.codes,
          indices: form.indices,
        })
          .then((v) => {
            if (live) setPreview(v);
          })
          .catch((e) => {
            if (live) setPreviewError(e.message);
          }),
      160,
    );
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [macro, selected?.id, form.dataset_id, form.codes, form.indices]);
  useEffect(() => {
    setCoverage(null);
    if (
      type !== "factor" ||
      !selected ||
      !options?.dataset_id ||
      !form.start ||
      !form.end ||
      (form.scope === "subset" && !form.codes.length)
    )
      return;
    let live = true;
    const timer = setTimeout(() => {
      api("/research-runs/factor-coverage", {
        asset_id: selected.id,
        dataset_id: form.dataset_id,
        start: form.start,
        end: form.end,
        scope: form.scope,
        codes: form.codes,
        horizon: Number(form.horizon),
      })
        .then((value) => {
          if (live) setCoverage(value);
        })
        .catch((error) => {
          if (live) setCoverage({ error: error.message });
        });
    }, 250);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [
    type,
    selected?.id,
    options?.dataset_id,
    form.start,
    form.end,
    form.scope,
    form.codes,
    form.horizon,
  ]);
  async function submit(e) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const body = {
        type,
        asset_id: form.asset_id,
        dataset_id: form.dataset_id,
        start: form.start,
        end: form.end,
        question: form.question,
        hypothesis: form.hypothesis,
        scope: macro ? "subset" : form.scope,
        codes: macro || form.scope === "subset" ? form.codes : [],
        indices: macro ? form.indices : [],
      };
      if (type === "factor") {
        body.groups = Number(form.groups);
        body.horizon = Number(form.horizon);
        if (form.trainEnd || form.validationStart)
          body.split = {
            train_end: form.trainEnd,
            validation_start: form.validationStart,
          };
      }
      if (["strategy", "combo"].includes(type)) {
        body.cash = form.cash;
        body.profile = form.profile;
      }
      if (!(await draft.flush()))
        throw new Error(
          "草稿写入未完成。请在连接恢复后重新提交，当前输入仍保留在本页。",
        );
      body.submission_key = draft.getId();
      const row = await api("/research-runs", body);
      onNavigate("runs", { type, record: row.id });
    } catch (reason) {
      setError(reason.message);
      setBusy(false);
    }
  }
  const goNew = () =>
    onNavigate("assets", { type: ASSET[type], action: "new" });
  return (
    <div className="rr">
      <header>
        <h1>发起研究或回测</h1>
        <p>选择你要验证的问题和已有版本。</p>
      </header>
      <nav className="rr-tabs rr-row" aria-label="选择研究方式">
        {Object.entries(MODES).map(([k, v]) => (
          <button
            key={k}
            aria-pressed={k === type}
            onClick={() => onNavigate("runs", { type: k })}
          >
            {v}
          </button>
        ))}
      </nav>
      {error && (
        <p role="alert" className="rr-alert">
          {error}
        </p>
      )}
      {!loaded && <p role="status">正在读取本机版本与数据…</p>}
      {previous && (
        <p className="rr-note">
          上次留有草稿「{previous.name}」。{" "}
          <button
            className="button text"
            onClick={() =>
              recover(previous.id).catch((e) => setError(e.message))
            }
          >
            继续编辑
          </button>
        </p>
      )}
      {loaded && (
        <form
          className="rr-section"
          onSubmit={submit}
          onBlur={() => draft.flush()}
        >
          <h2>{MODES[type]}</h2>
          <p className="rr-note">{DESCRIPTIONS[type]}</p>
          <div className="rr-grid">
            <Field title={TYPE_NAME[type] + "版本"}>
              <select
                value={form.asset_id}
                onChange={(e) => set({ asset_id: e.target.value })}
              >
                <option value="">选择已保存的{TYPE_NAME[type]}</option>
                {applicable.map((v) => (
                  <option key={v.id} value={v.id}>
                    {labelVersion(v)}
                  </option>
                ))}
              </select>
            </Field>
            <Field title="行情版本">
              <select
                value={form.dataset_id}
                onChange={(e) => updateDataset(e.target.value)}
                disabled={busy || !options?.datasets?.length}
              >
                {!form.dataset_id && (
                  <option value="">
                    {options?.datasets?.length
                      ? "请选择可用的数据版本"
                      : "暂无可用日线行情"}
                  </option>
                )}
                {options?.datasets?.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name} · {p.securities} 只 · {p.end} · {p.id.slice(-8)}
                  </option>
                ))}
              </select>
            </Field>
          </div>
          {options?.unavailable && (
            <p role="alert" className="rr-alert">
              上次草稿的数据版本当前不可用。请明确选择其他版本，或先恢复原数据。
            </p>
          )}
          {options?.datasets?.find((d) => d.id === form.dataset_id)
            ?.evidence_kind === "synthetic" && (
            <p className="rr-note">
              此版本为合成练习行情，投资结论须使用相应真实资料验证。
            </p>
          )}
          {!applicable.length && (
            <p>
              先保存一份{TYPE_NAME[type]}，就能在这里按版本运行。{" "}
              <button
                type="button"
                className="button secondary"
                onClick={goNew}
              >
                新建{TYPE_NAME[type]}
              </button>
            </p>
          )}
          {!options?.datasets?.length && (
            <p className="rr-alert">
              本机暂无可用于此项研究的行情。你仍可以保存定义或草稿。{" "}
              <button
                type="button"
                className="button text"
                onClick={() => onNavigate("data")}
              >
                查看数据覆盖
              </button>
            </p>
          )}
          {options?.calendar?.length > 0 && (
            <small>
              版本覆盖 {options.calendar[0]} 至 {options.calendar.at(-1)}，共{" "}
              {options.securities.length} 只股票。
            </small>
          )}
          {macro && selected && (
            <p>
              观察时段{" "}
              <b>
                {selected.definition.start} 至 {selected.definition.end}
              </b>{" "}
              · 历史回顾
              <br />
              {selected.definition.rationale}
              <br />
              <small>
                资料来源 {selected.definition.source || "未登记"} · 公开时间{" "}
                {selected.definition.published_at || "未登记，无法证明当时可知"}
              </small>
            </p>
          )}
          {!macro && (
            <>
              <Field title="要研究的问题">
                <input
                  value={form.question}
                  required
                  placeholder="例如，加入动量排序后，最先改变的是哪笔交易？"
                  onChange={(e) => set({ question: e.target.value })}
                />
              </Field>
              <div className="rr-grid">
                <Field title="开始交易日">
                  <input
                    type="date"
                    required
                    value={form.start}
                    min={options?.calendar[0]}
                    max={form.end}
                    onChange={(e) => set({ start: e.target.value })}
                  />
                </Field>
                <Field title="结束交易日">
                  <input
                    type="date"
                    required
                    value={form.end}
                    min={form.start}
                    max={options?.calendar.at(-1)}
                    onChange={(e) => set({ end: e.target.value })}
                  />
                </Field>
                <Field title="股票范围">
                  <select
                    value={form.scope}
                    onChange={(e) => set({ scope: e.target.value, codes: [] })}
                  >
                    <option value="dataset">本数据版本里的全部股票</option>
                    <option value="subset">我指定的股票</option>
                    {type === "factor" && (
                      <option value="declared_full_shsz">
                        检验沪深全市场应有范围及覆盖缺口
                      </option>
                    )}
                  </select>
                </Field>
              </div>
            </>
          )}
          {(macro || form.scope === "subset") && (
            <PickStocks
              options={options?.securities || []}
              chosen={form.codes}
              change={(v) => set({ codes: v })}
            />
          )}
          {macro && (
            <fieldset>
              <legend>观察指数</legend>
              <div className="rr-picks">
                {options?.indices?.map((i) => (
                  <label key={i.code}>
                    <input
                      type="checkbox"
                      checked={form.indices.includes(i.code)}
                      onChange={(e) =>
                        set({
                          indices: e.target.checked
                            ? [...form.indices, i.code]
                            : form.indices.filter((c) => c !== i.code),
                        })
                      }
                    />
                    {i.name} {i.provider_code}
                  </label>
                ))}
                {!options?.indices?.length && (
                  <small>本数据版本缺少已登记的价格指数。</small>
                )}
              </div>
              <small>可只选择指数。</small>
            </fieldset>
          )}
          {type === "factor" && (
            <div className="rr-grid">
              <Field title="未来收益持有期（交易日）">
                <input
                  type="number"
                  min="1"
                  max="252"
                  value={form.horizon}
                  required
                  onChange={(e) => set({ horizon: e.target.value })}
                />
              </Field>
              <Field title="按因子值分几组">
                <input
                  type="number"
                  min="2"
                  max="20"
                  value={form.groups}
                  required
                  onChange={(e) => set({ groups: e.target.value })}
                />
              </Field>
            </div>
          )}
          {(type === "strategy" || type === "combo") && (
            <div className="rr-grid">
              <Field title="初始资金（元）">
                <input
                  inputMode="decimal"
                  value={form.cash}
                  required
                  onChange={(e) => set({ cash: e.target.value })}
                />
              </Field>
              <Field title="执行与费用">
                <select
                  value={form.profile}
                  onChange={(e) => set({ profile: e.target.value })}
                >
                  <option value="historical">历史市场制度及费用</option>
                  <option value="jq">聚宽对照口径</option>
                </select>
              </Field>
            </div>
          )}
          {type === "combo" && selected && (
            <div className="rr-note">
              {Object.entries({
                strategy_id: "基础策略",
                factor_id: "叠加因子",
                macro_id: "宏观时段",
              }).map(([key, label]) => {
                const asset = versions.find(
                  (v) => v.id === selected.definition[key],
                );
                return (
                  <p key={key}>
                    {label}　{labelVersion(asset)}
                    {key === "macro_id" && asset
                      ? " · " +
                        asset.definition.start +
                        " 至 " +
                        asset.definition.end
                      : ""}
                  </p>
                );
              })}
              <p>
                回测日期独立于宏观时段。窗口外停止新机会，仍按原规则管理已有持仓。手选时段用于回顾研究。
              </p>
            </div>
          )}
          {!macro && (
            <details>
              <summary>研究假设与计算口径</summary>
              <Field title="研究假设">
                <textarea
                  rows="2"
                  value={form.hypothesis}
                  onChange={(e) => set({ hypothesis: e.target.value })}
                />
              </Field>
              {type === "factor" && (
                <>
                  <div className="rr-grid">
                    <Field title="探索段结束（可选）">
                      <input
                        type="date"
                        min={form.start}
                        max={form.end}
                        value={form.trainEnd}
                        required={!!form.validationStart}
                        onChange={(e) => set({ trainEnd: e.target.value })}
                      />
                    </Field>
                    <Field title="比较段开始（可选）">
                      <input
                        type="date"
                        min={form.start}
                        max={form.end}
                        value={form.validationStart}
                        required={!!form.trainEnd}
                        onChange={(e) =>
                          set({ validationStart: e.target.value })
                        }
                      />
                    </Field>
                  </div>
                  <p className="rr-note">
                    跨越比较起点的收益标签将从探索段剔除。两段结果均保留历史探索标记。
                  </p>
                </>
              )}
              <p className="rr-note">
                {type === "factor"
                  ? "因子值按保存版本的公式与价格口径。收益标签从次日开盘至第 N 个交易日收盘，并考虑复权。分组涨跌未扣交易费用。"
                  : "使用所选策略已保存的买卖规则；股票代码、股数、资金与费用约束由原模拟引擎核对。研究账户独立于每日计划。"}
              </p>
            </details>
          )}
          {!macro && selected && options?.dataset_id && (
            <div className="rr-note">
              <b>将按此范围运行</b>
              <p>
                {labelVersion(selected)} · {form.start} 至 {form.end} ·
                {
                  options.calendar.filter(
                    (d) => d >= form.start && d <= form.end,
                  ).length
                }{" "}
                个交易日 ·
                {form.scope === "subset"
                  ? form.codes.length
                  : options.securities.length}{" "}
                只已覆盖股票
                {form.scope === "declared_full_shsz"
                  ? "；全市场应纳资格另按来源审查。"
                  : "。"}
              </p>
              {type === "factor" &&
                (coverage?.error ? (
                  <p role="alert">{coverage.error}</p>
                ) : coverage ? (
                  <>
                    <p>
                      已收行情 {coverage.observed} /{" "}
                      {coverage.securities * coverage.sessions}{" "}
                      个股票日，扣除已知停牌后余 {coverage.unsuspended} 个。
                      首日有行情且满足 {coverage.needed} 根历史窗口的股票{" "}
                      {coverage.first_bar_coverage} / {coverage.securities} 只。
                      {coverage.python
                        ? "Python 对窗口和缺值的实际处理以所存代码为准。"
                        : "公式字段、复权可用性及历史缺口在运行中逐股核验。"}
                    </p>
                    <p>
                      按本版日历，{coverage.label_calendar_sessions} /{" "}
                      {coverage.sessions} 个信号日已到标签观察尾日。
                      {coverage.securities < Math.max(3, Number(form.groups)) &&
                        "目前选择的股票数不足以形成所设分组，仍可保存逐股原值。"}
                    </p>
                  </>
                ) : (
                  <p>正在核对所选范围的行情与历史窗口…</p>
                ))}
            </div>
          )}
          {draft.message && <small role="status">{draft.message}</small>}
          <div className="rr-row">
            <button className="button primary" disabled={!allowRun}>
              {busy ? "正在提交…" : ACTION[type]}
            </button>
            {!allowRun && !busy && (
              <small>
                {!selected
                  ? "请选择已有版本。"
                  : !options?.datasets?.length
                    ? "请先准备行情。"
                    : macro
                      ? "请选择股票或指数。"
                      : !form.question.trim()
                        ? "填写研究问题即可继续。"
                        : "请补齐日期和股票范围。"}
              </small>
            )}
          </div>
        </form>
      )}
      {previewError && (
        <p role="alert" className="rr-alert">
          {previewError}
        </p>
      )}
      {preview && <Observation value={preview} />}
    </div>
  );
}

export function ResearchRuns({
  type = "factor",
  assetId,
  datasetId,
  recordId,
  draftId,
  compareId,
  onNavigate,
}) {
  const mode = MODES[type] ? type : "factor";
  return recordId ? (
    <ResearchResult
      key={recordId}
      id={recordId}
      compareId={compareId}
      onNavigate={onNavigate}
    />
  ) : (
    <Runner
      key={[mode, assetId, datasetId, draftId].join(":")}
      type={mode}
      assetId={assetId}
      datasetId={datasetId}
      draftId={draftId || new URLSearchParams(location.search).get("draft")}
      onNavigate={onNavigate}
    />
  );
}
