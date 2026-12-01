import React, { useEffect, useRef, useState } from "react";
import { api, downloadJSON } from "./api.js";
import {
  AssetChoice,
  FactorFields,
  StrategyFields,
  LayerFields,
  newLayer,
  assetNames,
  useLabels,
  formatTime,
  pretty,
  briefVersion,
} from "./ResearchAssetFields.jsx";
import "./ResearchAssets.css";

const familyKey = () => crypto.randomUUID();
const blankTitle = (kind) => "未命名" + assetNames[kind];
const emptyIndex = { versions: [], drafts: [] };
const editorFrom = (value, refs = []) => ({
  mode: "form",
  text: pretty(value),
  factorRefs: refs,
});
const kinds = ["factor", "strategy", "macro-period", "combo"];
const compatible = (row) =>
  row.asset_type === "strategy" && row.source !== "legacy";
function freshDefinition(kind, templates, family) {
  if (kind === "strategy")
    return {
      ...structuredClone(templates.strategies.ma),
      family_id: family,
      name: "",
    };
  if (kind === "factor") return { ...templates.factor, name: "" };
  if (kind === "macro-period")
    return {
      name: "",
      start: "",
      end: "",
      rationale: "",
      source: "",
      published_at: "",
    };
  return {
    name: "",
    macro_id: "",
    strategy_id: "",
    factor_id: "",
    layer: newLayer(),
  };
}
function parseEditor(text) {
  const value = JSON.parse(text);
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw Error("定义须为 JSON 对象。");
  return value;
}
const sourceLabel = (row) =>
  row.source === "legacy"
    ? "历史快照策略"
    : row.source === "v04"
      ? "已保存日线策略"
      : assetNames[row.asset_type];
const hasForm = (type, v) =>
  v &&
  (type !== "strategy" ||
    (v.entry &&
      v.portfolio &&
      v.exit &&
      v.execution &&
      Array.isArray(v.factor_layers)));
function Action({ children, primary = false, ...props }) {
  return (
    <button
      type="button"
      className={"button " + (primary ? "primary" : "secondary")}
      {...props}
    >
      {children}
    </button>
  );
}
function createWriter(doc, signal) {
  let current = doc,
    queued = null,
    pending = null,
    active = true,
    failure = "";
  const publish = () => {
    if (active)
      signal({
        dirty: Boolean(queued || pending),
        error: failure,
        row: current,
      });
  };
  function flush() {
    if (pending) return pending;
    if (!queued) return Promise.resolve(current);
    pending = (async () => {
      while (queued) {
        const next = queued;
        queued = null;
        try {
          const saved = await api("/research-assets/drafts", {
            draft_id: current.id,
            revision: current.revision,
            asset_type: current.asset_type,
            family_id: current.family_id,
            base_id: current.base_id,
            ...next,
          });
          current = { ...saved, conflict: saved.conflict || current.conflict };
          failure = "";
        } catch (error) {
          queued = queued || next;
          failure = error.message;
          throw error;
        }
      }
      return current;
    })().finally(() => {
      pending = null;
      publish();
    });
    publish();
    return pending;
  }
  return {
    get row() {
      return current;
    },
    get dirty() {
      return Boolean(queued || pending);
    },
    update(value) {
      queued = value;
      failure = "";
      publish();
    },
    flush,
    close() {
      active = false;
      if (queued) flush().catch(() => {});
    },
  };
}

function AssetEditor({
  doc,
  templates,
  versions,
  onDone,
  onClose,
  onConflict,
}) {
  const kind = doc.asset_type;
  const [editor, setEditor] = useState(doc.editor);
  const [state, setState] = useState({ dirty: false, error: "", row: doc });
  const [message, setMessage] = useState(""),
    [busy, setBusy] = useState(false),
    [factorId, setFactorId] = useState(""),
    [use, setUse] = useState("rank");
  const [duplicateAllowed, setDuplicateAllowed] = useState(false);
  const timer = useRef(),
    writer = useRef(null);
  if (!writer.current) writer.current = createWriter(doc, setState);
  useEffect(() => {
    const confirmLeave = (e) => {
      if (writer.current.dirty) {
        writer.current.flush().catch(() => {});
        e.preventDefault();
        e.returnValue = "";
      }
    };
    const navigate = (event) => {
      if (writer.current.dirty && typeof event.detail?.resume === "function") {
        event.preventDefault();
        writer.current
          .flush()
          .then(() => event.detail.resume())
          .catch(() => event.detail.cancel?.());
      }
    };
    const hidden = () => {
      if (document.visibilityState === "hidden" && writer.current.dirty)
        writer.current.flush().catch(() => {});
    };
    window.addEventListener("workbench-before-navigate", navigate);
    document.addEventListener("visibilitychange", hidden);
    window.addEventListener("beforeunload", confirmLeave);
    return () => {
      clearTimeout(timer.current);
      window.removeEventListener("beforeunload", confirmLeave);
      window.removeEventListener("workbench-before-navigate", navigate);
      document.removeEventListener("visibilitychange", hidden);
      writer.current.close();
    };
  }, []);
  useEffect(() => {
    if (state.row.conflict && state.row.id !== doc.id)
      onConflict?.(state.row.id);
  }, [state.row.id, state.row.conflict, doc.id]);
  const draftRow = writer.current.row;
  let parsed = null;
  try {
    parsed = parseEditor(editor.text);
  } catch {}
  const name = parsed?.name || draftRow.name || blankTitle(kind);
  const duplicate = versions.find(
    (r) =>
      r.asset_type === kind &&
      r.family_id !== doc.family_id &&
      r.name === parsed?.name?.trim(),
  );
  function change(next) {
    let nextName = name;
    try {
      nextName = parseEditor(next.text).name || blankTitle(kind);
    } catch {}
    setEditor(next);
    setMessage("");
    setDuplicateAllowed(false);
    const session = writer.current;
    session.update({ name: nextName, editor: next });
    clearTimeout(timer.current);
    timer.current = setTimeout(() => session.flush().catch(() => {}), 450);
  }
  function changeDefinition(v, refs = editor.factorRefs || []) {
    change({ ...editor, text: pretty(v), factorRefs: refs });
  }
  function visualMode() {
    try {
      if (!hasForm(kind, parseEditor(editor.text)))
        throw Error("尚缺可视化所需字段，请在完整定义里补齐，原文已保留。");
      change({ ...editor, mode: "form" });
    } catch (e) {
      setMessage(e.message);
    }
  }
  async function saveVersion() {
    setMessage("");
    setBusy(true);
    try {
      await writer.current.flush();
      const definition = parseEditor(editor.text);
      const saved = await api("/research-assets/versions", {
        asset_type: kind,
        family_id: doc.family_id,
        parent_id: doc.base_id || null,
        definition,
        factor_refs: editor.factorRefs || [],
      });
      writer.current.update({
        name: saved.name,
        editor,
        saved_version_id: saved.id,
      });
      try {
        await writer.current.flush();
      } catch {
        onDone(saved, "正式版本已保存；工作草稿尚未标记完成。");
        return;
      }
      onDone(
        saved,
        "已保存「" + saved.name + "」 · 版本 " + briefVersion(saved) + "。",
      );
    } catch (err) {
      setMessage(
        err instanceof SyntaxError
          ? "JSON 格式待修正：" + err.message
          : err.message,
      );
    } finally {
      setBusy(false);
    }
  }
  function addFactor() {
    const row = versions.find((v) => v.id === factorId);
    if (!row) return;
    changeDefinition(
      {
        ...parsed,
        factor_layers: [
          ...parsed.factor_layers,
          { ...newLayer(use), factor: row.definition },
        ],
      },
      [
        ...(editor.factorRefs || []),
        { index: parsed.factor_layers.length, factor_id: row.id },
      ],
    );
    setFactorId("");
  }
  function removeLayer(index) {
    changeDefinition(
      {
        ...parsed,
        factor_layers: parsed.factor_layers.filter((_, i) => i !== index),
      },
      (editor.factorRefs || [])
        .filter((ref) => ref.index !== index)
        .map((ref) => ({
          ...ref,
          index: ref.index > index ? ref.index - 1 : ref.index,
        })),
    );
  }
  function template(key) {
    const old = parsed || {};
    const def = structuredClone(templates.strategies[key]);
    def.name = old.name || "";
    def.family_id = old.family_id || doc.family_id;
    if (old.factor_layers) def.factor_layers = old.factor_layers;
    changeDefinition(def);
  }
  const inputs = versions.filter((v) => v.asset_type === "factor");
  const savedState = state.error
    ? "草稿尚未保存：" + state.error
    : state.dirty
      ? "正在暂存修改…"
      : "草稿已暂存 · " + formatTime(state.row.updated_at);
  return (
    <section className="asset-panel asset-editor">
      <div className="asset-bar">
        <div>
          <h2>
            {doc.base_id ? "基于已有版本编辑" : "新建" + assetNames[kind]}
          </h2>
          <p aria-live="polite" className="asset-help">
            {savedState}
            {state.row.conflict
              ? " · 同一草稿已有更新，本次修改单独留为副本。"
              : ""}
          </p>
        </div>
        <Action
          disabled={busy}
          onClick={async () => {
            try {
              await writer.current.flush();
              onClose();
            } catch (e) {
              setMessage(e.message);
            }
          }}
        >
          返回列表
        </Action>
      </div>
      <fieldset disabled={busy}>
        <div className="asset-modes">
          <button
            type="button"
            aria-pressed={editor.mode !== "json"}
            onClick={visualMode}
          >
            表单编辑
          </button>
          <button
            type="button"
            aria-pressed={editor.mode === "json"}
            onClick={() => change({ ...editor, mode: "json" })}
          >
            完整 JSON
          </button>
        </div>
        {editor.mode === "json" || !hasForm(kind, parsed) ? (
          <>
            <label>
              完整定义 JSON
              <textarea
                aria-label="完整定义 JSON"
                className="asset-code"
                rows={18}
                value={editor.text}
                spellCheck={false}
                onChange={(e) => change({ ...editor, text: e.target.value })}
              />
            </label>
            <label>
              从 JSON 文件载入
              <input
                type="file"
                accept=".json,application/json"
                onChange={async (e) => {
                  const f = e.target.files[0];
                  if (f)
                    try {
                      const raw = await f.text();
                      let text = raw;
                      try {
                        const data = parseEditor(raw);
                        if (data.definition) text = pretty(data.definition);
                      } catch {}
                      change({ ...editor, text, mode: "json", factorRefs: [] });
                    } catch (err) {
                      setMessage(err.message);
                    }
                }}
              />
            </label>
          </>
        ) : (
          <>
            <label>
              {assetNames[kind]}名称
              <input
                autoComplete="off"
                placeholder={"给" + assetNames[kind] + "取名，方便下次查找"}
                value={parsed.name || ""}
                onChange={(e) =>
                  changeDefinition({ ...parsed, name: e.target.value })
                }
              />
            </label>
            {kind === "factor" && (
              <FactorFields
                data={parsed}
                onChange={changeDefinition}
                templates={templates}
                onError={setMessage}
              />
            )}
            {kind === "strategy" && (
              <>
                <details>
                  <summary>更换起始模板</summary>
                  <p className="asset-help">
                    应用模板将替换这份草稿的基础交易规则。名称和已添加的因子保留。
                  </p>
                  <div className="asset-actions">
                    {Object.entries(templates.strategies).map(([key, s]) => (
                      <Action key={key} onClick={() => template(key)}>
                        {s.name}
                      </Action>
                    ))}
                  </div>
                </details>
                <StrategyFields
                  data={parsed}
                  onChange={changeDefinition}
                  onError={setMessage}
                />
                <h3>策略使用的因子</h3>
                {parsed.factor_layers.map((layer, i) => (
                  <div className="asset-layer" key={i}>
                    <div className="asset-bar">
                      <strong>
                        {layer.factor?.name || "内嵌因子"} ·{" "}
                        {briefVersion(layer.factor)}
                      </strong>
                      <Action onClick={() => removeLayer(i)}>移除</Action>
                    </div>
                    <LayerFields
                      layer={layer}
                      update={(updated) =>
                        changeDefinition({
                          ...parsed,
                          factor_layers: parsed.factor_layers.map((x, n) =>
                            n === i ? updated : x,
                          ),
                        })
                      }
                    />
                  </div>
                ))}
                {inputs.length ? (
                  <>
                    <div className="asset-grid">
                      <AssetChoice
                        label="从因子库选择版本"
                        rows={inputs}
                        value={factorId}
                        onChange={setFactorId}
                      />
                      <label>
                        添加时的用途
                        <select
                          aria-label="添加时的用途"
                          value={use}
                          onChange={(e) => setUse(e.target.value)}
                        >
                          {Object.entries(useLabels).map(([v, l]) => (
                            <option key={v} value={v}>
                              {l}
                            </option>
                          ))}
                        </select>
                      </label>
                    </div>
                    <Action onClick={addFactor} disabled={!factorId}>
                      添加到此策略
                    </Action>
                  </>
                ) : (
                  <p className="asset-help">
                    还没有已保存的因子。可以先保存无附加因子的策略，或到因子库创建后回来继续。
                  </p>
                )}
              </>
            )}
            {kind === "macro-period" && (
              <>
                <div className="asset-grid">
                  {[
                    ["start", "观察开始日"],
                    ["end", "观察结束日"],
                  ].map(([k, l]) => (
                    <label key={k}>
                      {l}
                      <input
                        type="date"
                        value={parsed[k] || ""}
                        onChange={(e) =>
                          changeDefinition({ ...parsed, [k]: e.target.value })
                        }
                      />
                    </label>
                  ))}
                </div>
                <label>
                  为何关注这段时间
                  <textarea
                    rows={3}
                    value={parsed.rationale || ""}
                    onChange={(e) =>
                      changeDefinition({ ...parsed, rationale: e.target.value })
                    }
                  />
                </label>
                <details>
                  <summary>原始资料与时间</summary>
                  <label>
                    资料来源
                    <input
                      value={parsed.source || ""}
                      onChange={(e) =>
                        changeDefinition({ ...parsed, source: e.target.value })
                      }
                    />
                  </label>
                  <label>
                    已知的发布时间（含时区，如 2025-03-03T09:00:00+08:00）
                    <input
                      value={parsed.published_at || ""}
                      onChange={(e) =>
                        changeDefinition({
                          ...parsed,
                          published_at: e.target.value,
                        })
                      }
                    />
                  </label>
                </details>
                <p className="asset-help">
                  手选时段用于回顾历史。正式账户的宏观放行由账户绑定的规则和当时可知的原件决定。
                </p>
              </>
            )}
            {kind === "combo" && (
              <>
                <div className="asset-grid">
                  {[
                    ["macro_id", "macro-period", "观察时段版本"],
                    ["factor_id", "factor", "因子版本"],
                    ["strategy_id", "strategy", "基础策略版本"],
                  ].map(([k, t, l]) => (
                    <AssetChoice
                      key={k}
                      label={l}
                      value={parsed[k]}
                      onChange={(v) => changeDefinition({ ...parsed, [k]: v })}
                      rows={versions.filter(
                        (r) => r.asset_type === t && r.source !== "legacy",
                      )}
                    />
                  ))}
                </div>
                <LayerFields
                  layer={parsed.layer || newLayer()}
                  combo
                  update={(layer) => changeDefinition({ ...parsed, layer })}
                />
                <p className="asset-help">
                  保存三个输入的具体版本和作用规则。回测区间在运行时选择，可长于宏观时段。
                </p>
              </>
            )}
          </>
        )}
        {duplicate && (
          <div className="asset-note">
            已有同名{assetNames[kind]}「{duplicate.name}」 ·{" "}
            {briefVersion(duplicate)}。
            <label className="asset-check">
              <input
                type="checkbox"
                checked={duplicateAllowed}
                onChange={(e) => setDuplicateAllowed(e.target.checked)}
              />
              保留同名，作为另一个研究对象
            </label>
          </div>
        )}
        <div className="asset-actions">
          <Action
            primary
            onClick={saveVersion}
            disabled={Boolean(duplicate) && !duplicateAllowed}
          >
            {busy ? "正在保存…" : "保存版本"}
          </Action>
          <Action
            onClick={async () => {
              try {
                await writer.current.flush();
                setMessage("草稿已保存在这个工作区。");
              } catch (err) {
                setMessage(err.message);
              }
            }}
          >
            暂存草稿
          </Action>
          {parsed && (
            <Action
              onClick={() =>
                downloadJSON(
                  (parsed.name || blankTitle(kind)) + ".json",
                  parsed,
                )
              }
            >
              导出定义
            </Action>
          )}
        </div>
      </fieldset>
      <p className="asset-help">
        保存研究版本会保留旧版。要启用每日运行，请在「每日计划与账户」选择账户和生效日。
      </p>
      {message && (
        <p role="status" className="asset-note">
          {message}
        </p>
      )}
    </section>
  );
}

function AssetDetail({
  row,
  versions,
  onEdit,
  onOpen,
  onRun,
  onAttach,
  onExtract,
  onLegacy,
  onPicks,
  onBack,
}) {
  const [candidate, setCandidate] = useState(""),
    [chosenUse, setChosenUse] = useState("rank");
  const related = versions.filter(
    (v) => v.asset_type === row.asset_type && v.family_id === row.family_id,
  );
  const factorUses = versions.filter(
    (v) =>
      v.asset_type === "strategy" &&
      v.factor_refs?.some((ref) => ref.factor_id === row.id),
  );
  const d = row.definition || {};
  const summary =
    row.asset_type === "factor"
      ? {
          momentum: "区间涨幅",
          ma_gap: "价格偏离均线",
          volatility: "收益波动率",
          field: "单项字段",
          python: "Python 自定义",
        }[d.kind]
      : row.asset_type === "strategy"
        ? d.purpose
        : row.asset_type === "macro-period"
          ? d.rationale
          : "固定三个输入版本，运行时再选研究区间。";
  return (
    <div className="asset-detail">
      <section className="asset-panel">
        <div className="asset-bar">
          <div>
            <p className="asset-help">{sourceLabel(row)} · 已保存版本</p>
            <h2>{row.name}</h2>
            <p className="asset-help">
              {formatTime(row.created_at)} · {briefVersion(row)}
            </p>
          </div>
          <Action onClick={onBack}>返回列表</Action>
        </div>
        {summary && <p>{summary}</p>}
        {row.asset_type === "factor" && (
          <p>
            历史窗口 {d.window} 个交易日 ·{" "}
            {d.price_basis === "adjusted" ? "当时已知复权" : "原始价格"}
            {d.field ? " · " + d.field : ""}
          </p>
        )}
        {row.asset_type === "macro-period" && (
          <p>
            {d.start} 至 {d.end} · 历史观察。
            {d.source ? "资料来源：" + d.source : ""}{" "}
            {d.published_at ? "公布于 " + d.published_at : ""}
          </p>
        )}
        {row.asset_type === "strategy" && row.source !== "legacy" && (
          <>
            <h3>该版本使用的因子</h3>
            {!d.factor_layers?.length ? (
              <p className="asset-help">未使用附加因子，可独立回测。</p>
            ) : (
              d.factor_layers.map((layer, i) => {
                const id = row.factor_refs?.find(
                  (r) => r.index === i,
                )?.factor_id;
                const factor = versions.find((r) => r.id === id);
                return (
                  <div className="asset-item" key={i}>
                    <div>
                      <strong>{layer.factor?.name || "内嵌因子"}</strong>
                      <small>
                        {layer.uses.map((u) => useLabels[u] || u).join("、")} ·{" "}
                        {briefVersion(layer.factor)}
                      </small>
                    </div>
                    {factor ? (
                      <Action onClick={() => onOpen(factor)}>
                        查看因子版本
                      </Action>
                    ) : (
                      <Action onClick={() => onExtract(layer.factor)}>
                        另存为我的因子
                      </Action>
                    )}
                  </div>
                );
              })
            )}
          </>
        )}
        {row.asset_type === "combo" && (
          <div>
            {[
              ["macro_id", "观察时段"],
              ["strategy_id", "策略"],
              ["factor_id", "因子"],
            ].map(([k, l]) => {
              const v = versions.find((x) => x.id === d[k]);
              return (
                <div key={k} className="asset-item">
                  <span>{l}</span>
                  {v ? (
                    <button
                      type="button"
                      className="asset-link"
                      onClick={() => onOpen(v)}
                    >
                      {v.name} · {briefVersion(v)}
                    </button>
                  ) : (
                    <code>{d[k]}</code>
                  )}
                </div>
              );
            })}
            <p>
              因子用途 · {d.layer?.uses?.map((u) => useLabels[u]).join("、")}
              {d.layer?.filter
                ? " " + d.layer.filter.operator + " " + d.layer.filter.threshold
                : ""}
            </p>
          </div>
        )}
        <div className="asset-actions">
          {row.source === "legacy" ? (
            <Action primary onClick={() => onLegacy(row)}>
              打开原规格编辑器
            </Action>
          ) : (
            <>
              <Action primary onClick={() => onRun(row)}>
                {row.asset_type === "macro-period"
                  ? "观察时段行情"
                  : row.asset_type === "factor"
                    ? "单独研究此因子"
                    : "用此版本回测"}
              </Action>
              <Action onClick={() => onEdit(row)}>基于此版继续</Action>
              {row.asset_type === "strategy" && (
                <Action onClick={() => onPicks(row)}>查看每日选股</Action>
              )}
            </>
          )}
          <Action onClick={() => downloadJSON(row.name + ".json", d)}>
            导出定义
          </Action>
        </div>
        <details>
          <summary>查看此版本的完整定义</summary>
          <pre>{pretty(d)}</pre>
        </details>
      </section>
      {row.asset_type === "factor" && (
        <section className="asset-panel">
          <h3>在策略中使用</h3>
          {factorUses.length ? (
            <div>
              {factorUses.map((v) => (
                <div className="asset-item" key={v.id}>
                  <button
                    type="button"
                    className="asset-link"
                    onClick={() => onOpen(v)}
                  >
                    {v.name} · {briefVersion(v)}
                  </button>
                  <small>
                    {v.factor_refs
                      .filter((r) => r.factor_id === row.id)
                      .map((r) =>
                        v.definition.factor_layers[r.index]?.uses
                          .map((u) => useLabels[u])
                          .join("、"),
                      )
                      .join(" / ")}
                  </small>
                </div>
              ))}
            </div>
          ) : (
            <p className="asset-help">此因子版本还没有被库中的策略引用。</p>
          )}
          <div className="asset-grid">
            <AssetChoice
              label="要加入的策略（也可新建）"
              value={candidate}
              rows={versions.filter(compatible)}
              onChange={setCandidate}
            />
            <label>
              因子用途
              <select
                aria-label="因子用途"
                value={chosenUse}
                onChange={(e) => setChosenUse(e.target.value)}
              >
                {Object.entries(useLabels).map(([id, l]) => (
                  <option key={id} value={id}>
                    {l}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <Action
            onClick={() =>
              onAttach(
                row,
                versions.find((v) => v.id === candidate),
                chosenUse,
              )
            }
          >
            {candidate ? "加入所选策略草稿" : "用此因子新建策略"}
          </Action>
        </section>
      )}
      <section className="asset-panel">
        <h3>历史版本</h3>
        <div className="asset-stack">
          {related.map((v) => (
            <div className="asset-item" key={v.id}>
              <div>
                <strong>{v.name}</strong>
                <small>
                  {formatTime(v.created_at)} · {briefVersion(v)}
                </small>
              </div>
              {v.id === row.id ? (
                <span>当前查看</span>
              ) : (
                <Action onClick={() => onOpen(v)}>查看此版</Action>
              )}
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}

export function ResearchAssets({
  type = "factor",
  intent = {},
  onRun,
  onNavigate,
  onSaved,
}) {
  const kind = kinds.includes(type) ? type : "factor",
    action = intent?.action,
    identity = intent?.id;
  const routeKey = JSON.stringify([kind, action, identity, intent?.key]);
  const [catalog, setCatalog] = useState(emptyIndex),
    [templates, setTemplates] = useState(null),
    [loadedKey, setLoaded] = useState(null);
  const [doc, setDoc] = useState(null),
    [query, setQuery] = useState(""),
    [message, setMessage] = useState(""),
    [error, setError] = useState(""),
    [tick, setTick] = useState(0);
  const [localVersion, setLocalVersion] = useState(null);
  const newKey = useRef(null);
  const go = (selected, detail = {}) =>
    onNavigate("assets", { type: selected, ...detail });
  const open = (row) => go(row.asset_type, { action: "open", id: row.id });
  async function startDraft(
    draftKind,
    base = null,
    definition = null,
    refs = null,
    editor = null,
  ) {
    const family = base?.family_id || familyKey();
    const v =
      definition ||
      base?.definition ||
      freshDefinition(draftKind, templates, family);
    const content = editor || editorFrom(v, refs || base?.factor_refs || []);
    const draft = await api("/research-assets/drafts", {
      draft_id: "draft-" + familyKey(),
      revision: 0,
      asset_type: draftKind,
      name: v.name || blankTitle(draftKind),
      family_id: family,
      base_id: base?.id || null,
      editor: content,
    });
    setDoc(draft);
    go(draftKind, { action: "draft", id: draft.id });
    return draft;
  }
  function guard(operation) {
    return (...args) =>
      Promise.resolve(operation(...args)).catch((e) => setError(e.message));
  }
  useEffect(() => {
    let active = true;
    setError("");
    setLoaded(null);
    setLocalVersion(null);
    const jobs = [
      api("/research-assets"),
      templates
        ? Promise.resolve(templates)
        : api("/research-assets/templates"),
    ];
    if (action === "draft" && identity)
      jobs.push(api("/research-assets/drafts/" + encodeURIComponent(identity)));
    if (action === "open" && identity)
      jobs.push(
        api("/research-assets/versions/" + encodeURIComponent(identity)),
      );
    Promise.all(jobs)
      .then(async ([assets, parts, record]) => {
        if (!active) return;
        setCatalog(assets);
        setTemplates(parts);
        setLoaded(routeKey);
        if (action === "new") {
          const key = kind + String(intent?.key || "");
          if (newKey.current === key) return;
          newKey.current = key;
          const family = familyKey(),
            definition = freshDefinition(kind, parts, family);
          const draft = await api("/research-assets/drafts", {
            draft_id: "draft-" + familyKey(),
            revision: 0,
            asset_type: kind,
            name: blankTitle(kind),
            family_id: family,
            base_id: null,
            editor: editorFrom(definition),
          });
          if (active) {
            setDoc(draft);
            go(kind, { action: "draft", id: draft.id });
          }
        } else {
          newKey.current = null;
          if (action === "draft" && record) {
            if (record.source === "v04") {
              const baseFamily = familyKey();
              const copy = await api("/research-assets/drafts", {
                draft_id: "draft-" + familyKey(),
                revision: 0,
                asset_type: "strategy",
                name: record.name,
                family_id: baseFamily,
                base_id: null,
                editor: record.editor,
              });
              if (active) {
                setDoc(copy);
                go("strategy", { action: "draft", id: copy.id });
              }
            } else setDoc(record);
          } else setDoc(null);
          if (action === "open") setLocalVersion(record);
        }
      })
      .catch((e) => {
        if (active) {
          setError(e.message);
          setLoaded(routeKey);
          newKey.current = null;
        }
      });
    return () => {
      active = false;
    };
  }, [kind, action, identity, intent?.key, tick]);
  useEffect(() => {
    setQuery("");
  }, [kind]);
  const all = catalog.versions.filter((v) => v.asset_type === kind);
  const search = query.trim().toLowerCase();
  const families = new Map();
  for (const v of all) {
    if (
      ![v.name, v.version, v.id].some((item) =>
        String(item || "")
          .toLowerCase()
          .includes(search),
      )
    )
      continue;
    if (!families.has(v.family_id)) families.set(v.family_id, []);
    families.get(v.family_id).push(v);
  }
  const filteredDrafts = catalog.drafts.filter(
    (d) => d.asset_type === kind && d.name?.toLowerCase().includes(search),
  );
  const current =
    localVersion || catalog.versions.find((v) => v.id === identity);
  function afterSave(row, notice) {
    setMessage(notice);
    onSaved?.(row);
    open(row);
  }
  return (
    <div className="asset-workspace">
      <nav className="asset-modes asset-tabs" aria-label="研究资产类别">
        {kinds.map((k) => (
          <button
            type="button"
            aria-current={k === kind ? "page" : undefined}
            aria-pressed={k === kind}
            key={k}
            onClick={() => {
              setMessage("");
              go(k);
            }}
          >
            {assetNames[k]}
            {["factor", "strategy"].includes(k) ? "库" : ""}
          </button>
        ))}
      </nav>
      <header className="asset-bar">
        <div>
          <h1>
            {assetNames[kind]}
            {["factor", "strategy"].includes(kind) ? "库" : ""}
          </h1>
          <p className="asset-help">
            {
              {
                factor: "保存研究指标，单独检验表现，或选入多条策略。",
                strategy: "按名称找回基础规则和历史版本，再决定是否回测。",
                "macro-period": "保存关注的历史时段，观察其间的个股与指数。",
                combo: "固定宏观时段、因子及基础策略，使用同一组版本再作比较。",
              }[kind]
            }
          </p>
        </div>
        {!action && (
          <Action
            primary
            disabled={!templates}
            onClick={guard(() => startDraft(kind))}
          >
            新建{assetNames[kind]}
          </Action>
        )}
      </header>
      {message && (
        <p role="status" className="asset-note">
          {message}
        </p>
      )}
      {error && (
        <p role="alert" className="asset-error">
          {error}{" "}
          <Action onClick={() => setTick((x) => x + 1)}>重新读取</Action>
        </p>
      )}
      {loadedKey !== routeKey ? (
        <p role="status">正在读取本机研究资产…</p>
      ) : action === "draft" && doc?.id === identity && templates ? (
        <AssetEditor
          key={doc.id}
          doc={doc}
          versions={catalog.versions}
          templates={templates}
          onDone={afterSave}
          onClose={() => go(kind)}
          onConflict={(id) => {
            setMessage("原草稿已有其他修改，本次输入已另存副本。");
            go(kind, { action: "draft", id });
          }}
        />
      ) : action === "open" && current ? (
        <AssetDetail
          key={current.id}
          row={current}
          versions={catalog.versions}
          onRun={onRun}
          onOpen={open}
          onBack={() => go(kind)}
          onEdit={guard((row) => startDraft(row.asset_type, row))}
          onLegacy={(s) => onNavigate("strategies", { id: s.id })}
          onPicks={(s) => onNavigate("picks", { strategy: s.id })}
          onExtract={guard((factor) =>
            startDraft("factor", null, structuredClone(factor)),
          )}
          onAttach={guard((factor, base, use) => {
            const s = base
              ? structuredClone(base.definition)
              : freshDefinition("strategy", templates, familyKey());
            const refs = [
              ...(base?.factor_refs || []),
              { index: s.factor_layers.length, factor_id: factor.id },
            ];
            s.factor_layers.push({
              ...newLayer(use),
              factor: factor.definition,
            });
            return startDraft("strategy", base, s, refs);
          })}
        />
      ) : action ? (
        <p role="status">
          {error ? "请回到研究库重新选择记录。" : "正在打开编辑任务…"}
        </p>
      ) : (
        <section className="asset-panel">
          <label className="asset-find">
            按名称或版本查找
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={"搜索我的" + assetNames[kind]}
            />
          </label>
          {filteredDrafts.length > 0 && (
            <>
              <h2>继续草稿</h2>
              {filteredDrafts.map((d) => (
                <div className="asset-item" key={d.id}>
                  <div>
                    <strong>{d.name}</strong>
                    <small>草稿 · {formatTime(d.updated_at)}</small>
                  </div>
                  <Action
                    onClick={() => go(kind, { action: "draft", id: d.id })}
                  >
                    继续编辑
                  </Action>
                </div>
              ))}
            </>
          )}
          <h2>已保存{assetNames[kind]}</h2>
          {!families.size && (
            <p className="asset-help">
              {query
                ? "没有匹配的记录，换个名称或缩短版本号再试。"
                : "还没有已保存的" + assetNames[kind] + "。可以从右上角新建。"}
            </p>
          )}
          {[...families.entries()].map(([family, rows]) => (
            <div className="asset-item" key={family}>
              <div>
                <button
                  type="button"
                  className="asset-link"
                  onClick={() => open(rows[0])}
                >
                  {rows[0].name}
                </button>
                <small>
                  {sourceLabel(rows[0])} ·{" "}
                  {all.filter((v) => v.family_id === family).length} 个版本 ·{" "}
                  {formatTime(rows[0].created_at)} · {briefVersion(rows[0])}
                </small>
              </div>
              <Action onClick={() => open(rows[0])}>查看版本</Action>
            </div>
          ))}
        </section>
      )}
    </div>
  );
}
