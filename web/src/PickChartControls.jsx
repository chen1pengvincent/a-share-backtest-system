import React, { useEffect, useRef, useState } from "react";
import {
  MAINS,
  SUBS,
  FIVE,
  LABELS,
  parseImport,
  applyPersonal,
} from "./PickChartModel.js";

const panels = {
  main: "主图指标",
  sub: "副图",
  styles: "线条样式",
  personal: "个人指标",
};
const blank = () => ({ name: "", pane: "main", expr: "" });
export default function PickChartControls({
  prefs,
  subs,
  groups,
  commit,
  storageKey,
}) {
  const [menu, setMenu] = useState(null),
    [editing, setEdit] = useState(null),
    [removing, setRemove] = useState(null);
  const [draft, setDraft] = useState(blank),
    [notice, setNotice] = useState(""),
    [lineKey, setLineKey] = useState("");
  const root = useRef(null),
    trigger = useRef(null),
    busy = useRef(false);
  const latest = useRef({ prefs, subs, commit });
  latest.current = { prefs, subs, commit };
  useEffect(() => {
    function dismiss(e) {
      if (!root.current?.contains(e.target)) setMenu(null);
    }
    function escape(e) {
      if (e.key === "Escape" && menu) {
        e.preventDefault();
        e.stopPropagation();
        setMenu(null);
        trigger.current?.focus();
      }
    }
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", escape, true);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", escape, true);
    };
  }, [menu]);
  useEffect(() => {
    try {
      const old = JSON.parse(sessionStorage.getItem(storageKey + ".draft"));
      if (old?.draft) {
        setDraft(old.draft);
        setEdit(old.editing);
      }
    } catch {}
    return () => {
      busy.current = false;
    };
  }, [storageKey]);
  function changeDraft(next, id = editing) {
    setDraft(next);
    setEdit(id);
    setNotice("");
    try {
      sessionStorage.setItem(
        storageKey + ".draft",
        JSON.stringify({ draft: next, editing: id }),
      );
    } catch {}
  }
  function save(rows, edit = null, fromForm = false) {
    const state = latest.current;
    const next = applyPersonal(state.prefs, state.subs, rows, edit);
    if (!state.commit(next)) return;
    if (fromForm) changeDraft(blank(), null);
    setNotice("已保存并应用 " + rows.map((x) => x.name).join("、") + "。");
  }
  async function readFile(event) {
    const selected = event.target.files?.[0];
    event.target.value = "";
    if (!selected || busy.current) return;
    const pane = draft.pane;
    busy.current = true;
    try {
      const content = new TextDecoder("utf-8", { fatal: true }).decode(
        await selected.arrayBuffer(),
      );
      if (!root.current) return;
      save(
        parseImport(
          content,
          selected.name.split(".").pop().toLowerCase(),
          pane,
        ),
      );
    } catch (e) {
      setNotice("导入失败。" + e.message);
    } finally {
      busy.current = false;
    }
  }
  function remove(item) {
    const sub = prefs.sub === null ? null : subs.filter((id) => id !== item.id);
    const styles = { ...prefs.styles };
    delete styles["main:custom:" + item.id];
    delete styles["pane:" + item.id + ":custom"];
    if (
      !commit({
        ...prefs,
        sub,
        styles,
        main: prefs.main.filter((id) => id !== item.id),
        personal: prefs.personal.filter((x) => x.id !== item.id),
      })
    )
      return;
    if (editing === item.id) changeDraft(blank(), null);
    setRemove(null);
    setNotice("已删除「" + item.name + "」。");
  }
  const defs = (pane) => [
    ...(pane === "main" ? MAINS : SUBS).map((id) => ({ id, name: LABELS[id] })),
    ...prefs.personal.filter((v) => v.pane === pane),
  ];
  const choices = (pane, ids) =>
    defs(pane).map((item) => (
      <label className="pc-choice" key={item.id}>
        <input
          type="checkbox"
          checked={ids.includes(item.id)}
          onChange={(e) =>
            commit({
              ...prefs,
              [pane]: e.target.checked
                ? [...ids, item.id]
                : ids.filter((x) => x !== item.id),
            })
          }
        />
        {item.name}
      </label>
    ));
  function move(i, step) {
    const next = subs.slice();
    [next[i], next[i + step]] = [next[i + step], next[i]];
    commit({ ...prefs, sub: next });
  }
  const flat = groups.flatMap((g) => g.lines),
    line = flat.find((l) => l.key === lineKey) || flat[0];
  const updateStyle = (key, value) => {
    const overrides = { ...prefs.styles[line.key] };
    if (value == null) delete overrides[key];
    else overrides[key] = value;
    commit({ ...prefs, styles: { ...prefs.styles, [line.key]: overrides } });
  };
  return (
    <div className="pc-controls" ref={root}>
      <div className="pc-period" role="group" aria-label="K 线周期">
        {["day", "week"].map((p) => (
          <button
            type="button"
            key={p}
            aria-pressed={prefs.period === p}
            onClick={() => commit({ ...prefs, period: p })}
          >
            {p === "day" ? "日 K" : "周 K"}
          </button>
        ))}
      </div>
      {Object.entries(panels).map(([key, label]) => (
        <button
          type="button"
          key={key}
          aria-expanded={menu === key}
          onClick={(e) => {
            trigger.current = e.currentTarget;
            setMenu(menu === key ? null : key);
            setNotice("");
          }}
        >
          {label}
          {key === "sub" ? " · " + subs.length : ""}
        </button>
      ))}
      {menu && (
        <section aria-label={panels[menu]} className="pc-options">
          <header>
            <strong>{panels[menu]}</strong>
            <button
              type="button"
              onClick={() => {
                setMenu(null);
                trigger.current?.focus();
              }}
            >
              关闭
            </button>
          </header>
          {menu === "main" && (
            <div className="pc-choices">{choices("main", prefs.main)}</div>
          )}
          {menu === "sub" && (
            <>
              <p>
                {prefs.sub === null
                  ? "自动布局按屏幕尺寸显示 2 或 5 幅副图。"
                  : "已固定当前副图与顺序。"}
              </p>
              <div className="pc-actions">
                <button
                  type="button"
                  aria-pressed={prefs.sub === null}
                  onClick={() => commit({ ...prefs, sub: null })}
                >
                  自动布局
                </button>
                <button
                  type="button"
                  onClick={() => commit({ ...prefs, sub: [...FIVE] })}
                >
                  使用五副图
                </button>
              </div>
              <div className="pc-choices">{choices("sub", subs)}</div>
              {subs.length > 1 && (
                <ol className="pc-order">
                  {subs.map((id, i) => (
                    <li key={id}>
                      <span>{defs("sub").find((v) => v.id === id)?.name}</span>
                      <button
                        type="button"
                        aria-label={"上移副图 " + (i + 1)}
                        disabled={i === 0}
                        onClick={() => move(i, -1)}
                      >
                        上移
                      </button>
                      <button
                        type="button"
                        aria-label={"下移副图 " + (i + 1)}
                        disabled={i === subs.length - 1}
                        onClick={() => move(i, 1)}
                      >
                        下移
                      </button>
                    </li>
                  ))}
                </ol>
              )}
            </>
          )}
          {menu === "styles" &&
            (line ? (
              <>
                <label>
                  调整线条
                  <select
                    aria-label="调整线条"
                    value={line.key}
                    onChange={(e) => setLineKey(e.target.value)}
                  >
                    {groups
                      .filter((g) => g.lines.length)
                      .map((g) => (
                        <optgroup
                          key={g.id}
                          label={
                            g.id === "price" ? "主图" : "副图 · " + g.label
                          }
                        >
                          {g.lines.map((l) => (
                            <option key={l.key} value={l.key}>
                              {g.id === "price" ? "主图" : g.label} · {l.label}
                            </option>
                          ))}
                        </optgroup>
                      ))}
                  </select>
                </label>
                <div className="pc-style-fields">
                  <label>
                    颜色
                    <input
                      type="color"
                      value={line.color}
                      onChange={(e) => updateStyle("color", e.target.value)}
                    />
                  </label>
                  <label>
                    {line.mark === "bar" ? "柱边线型" : "线型"}
                    <select
                      aria-label={line.mark === "bar" ? "柱边线型" : "线型"}
                      value={line.pattern}
                      onChange={(e) => updateStyle("pattern", e.target.value)}
                    >
                      <option value="solid">实线</option>
                      <option value="dashed">虚线</option>
                      <option value="dotted">点线</option>
                    </select>
                  </label>
                  <label>
                    线宽
                    <select
                      aria-label="线宽"
                      value={line.width}
                      onChange={(e) => updateStyle("width", +e.target.value)}
                    >
                      {[1, 2, 3, 4, 5].map((n) => (
                        <option key={n} value={n}>
                          {n} px
                        </option>
                      ))}
                    </select>
                  </label>
                  <span
                    className="pc-line-preview"
                    aria-label="线条预览"
                    style={{
                      borderTop:
                        line.width + "px " + line.pattern + " " + line.color,
                    }}
                  />
                </div>
                <div className="pc-actions">
                  {line.mark === "bar" && (
                    <button
                      type="button"
                      onClick={() => updateStyle("color", null)}
                    >
                      按行情着色
                    </button>
                  )}
                  <button
                    type="button"
                    disabled={!Object.keys(prefs.styles[line.key] || {}).length}
                    onClick={() => {
                      const styles = { ...prefs.styles };
                      delete styles[line.key];
                      commit({ ...prefs, styles });
                    }}
                  >
                    恢复这条的默认样式
                  </button>
                </div>
              </>
            ) : (
              <p>请先添加图表指标。</p>
            ))}
          {menu === "personal" && (
            <>
              <p>保存在当前浏览器的这个工作区。图表公式只参与行情展示。</p>
              {prefs.personal.map((item) => (
                <div className="pc-saved" key={item.id}>
                  <strong>{item.name}</strong>
                  <small>{item.pane === "main" ? "主图" : "副图"}</small>
                  <code>{item.expr}</code>
                  <button
                    type="button"
                    aria-label={"编辑" + item.name}
                    onClick={() => changeDraft({ ...item }, item.id)}
                  >
                    编辑
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      removing === item.id ? remove(item) : setRemove(item.id)
                    }
                  >
                    {removing === item.id ? "确认删除" : "删除"}
                  </button>
                  {removing === item.id && (
                    <button type="button" onClick={() => setRemove(null)}>
                      保留
                    </button>
                  )}
                </div>
              ))}
              <label>
                指标名称
                <input
                  value={draft.name}
                  onChange={(e) =>
                    changeDraft({ ...draft, name: e.target.value })
                  }
                  placeholder="例如：五期均价"
                />
              </label>
              <label>
                绘制位置
                <select
                  value={draft.pane}
                  onChange={(e) =>
                    changeDraft({ ...draft, pane: e.target.value })
                  }
                >
                  <option value="main">主图叠加</option>
                  <option value="sub">独立副图</option>
                </select>
              </label>
              <label>
                单行公式
                <input
                  value={draft.expr}
                  spellCheck={false}
                  onChange={(e) =>
                    changeDraft({ ...draft, expr: e.target.value })
                  }
                  placeholder="MA(CLOSE,5)"
                />
              </label>
              <small>
                字段 OPEN、HIGH、LOW、CLOSE、VOLUME、AMOUNT。支持四则运算及
                MA、EMA、REF、ABS，周期为 1 至 2500 的整数。
              </small>
              <div className="pc-actions">
                <button
                  type="button"
                  onClick={() => {
                    try {
                      save([draft], editing, true);
                    } catch (e) {
                      setNotice(e.message);
                    }
                  }}
                >
                  {editing ? "保存修改并应用" : "保存并应用"}
                </button>
                {editing && (
                  <button
                    type="button"
                    onClick={() => changeDraft(blank(), null)}
                  >
                    取消编辑
                  </button>
                )}
              </div>
              <label>
                导入指标文件
                <input type="file" accept=".json,.txt" onChange={readFile} />
              </label>
              <details>
                <summary>查看文件格式</summary>
                <small>
                  UTF-8 TXT 可写多条，使用上方绘制位置。JSON
                  可逐条指定位置。整批验证通过后一起保存。
                </small>
                <pre>
                  {"五期均价:MA(CLOSE,5);\n振幅:HIGH-LOW;\n" +
                    JSON.stringify(
                      {
                        version: 1,
                        indicators: [
                          { name: "振幅", pane: "sub", expr: "HIGH-LOW" },
                        ],
                      },
                      null,
                      2,
                    )}
                </pre>
              </details>
            </>
          )}
          {notice && <p role="status">{notice}</p>}
        </section>
      )}
    </div>
  );
}
