import React, {
  Fragment,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import PickChartControls from "./PickChartControls.jsx";
import PickChartPane, { AXIS_LEFT, AXIS_RIGHT } from "./PickChartPane.jsx";
import {
  MAINS,
  SUBS,
  clamp,
  dateTicks,
  defaultSubs,
  defaultWeights,
  fitHeights,
  groupsFor,
  initialPrefs,
  plotMinimum,
  quoteRows,
  rememberWindow,
  resizePair,
  visibleWindow,
} from "./PickChartModel.js";
import "./PickChart.css";

const roomQuery = "(min-width: 1850px) and (min-height: 950px)";
// The parent can unmount the chart while loading the next frozen security.
const viewports = new Map();
function readViewport(key) {
  if (viewports.has(key)) return viewports.get(key);
  try {
    const saved = JSON.parse(sessionStorage.getItem(key + ".viewport"));
    return saved &&
      ["day", "week"].includes(saved.period) &&
      Number.isInteger(saved.count) &&
      saved.count > 0 &&
      typeof saved.start === "string" &&
      typeof saved.end === "string"
      ? saved
      : null;
  } catch {
    return null;
  }
}
function readPrefs(key) {
  const empty = initialPrefs(),
    text = localStorage.getItem(key);
  if (!text) return empty;
  const data = JSON.parse(text);
  if (data?.version !== 1) throw Error("当前浏览器保存的图表版本无法读取。");
  const personal = Array.isArray(data.personal)
    ? data.personal.filter(
        (p) =>
          typeof p?.id === "string" &&
          typeof p.name === "string" &&
          typeof p.expr === "string" &&
          ["main", "sub"].includes(p.pane),
      )
    : [];
  const ids = (group, list, defaults) =>
    Array.isArray(list)
      ? [
          ...new Set(
            list.filter(
              (id) =>
                defaults.includes(id) ||
                personal.some((p) => p.id === id && p.pane === group),
            ),
          ),
        ]
      : empty[group];
  return {
    ...empty,
    period: data.period === "week" ? "week" : "day",
    main: ids("main", data.main, MAINS),
    sub: data.sub == null ? null : ids("sub", data.sub, SUBS),
    personal,
    styles: data.styles || {},
    heights: data.heights || {},
  };
}

function Chart({
  bars,
  name,
  securityId,
  signalDate,
  workspaceKey = "local",
  focus = false,
  onQuoteChange,
  basisLabel = "不复权原价",
}) {
  const storageKey = "ashare.pick-chart.v1." + workspaceKey;
  const [initial] = useState(() => {
    try {
      return { prefs: readPrefs(storageKey) };
    } catch (e) {
      return { prefs: initialPrefs(), error: e.message };
    }
  });
  const [prefs, setPrefs] = useState(initial.prefs),
    [error, setError] = useState(initial.error || "");
  const [roomy, setRoomy] = useState(
    () => window.matchMedia(roomQuery).matches,
  );
  const [windowChoice, setWindowChoice] = useState(() =>
      readViewport(storageKey),
    ),
    [chosenDate, setDate] = useState(null),
    [temporary, setTemporary] = useState(null);
  const [geometry, setGeometry] = useState({ width: 800, available: 450 });
  const view = useRef(null),
    mouse = useRef(null),
    resizing = useRef(null),
    handlers = useRef(null),
    lastQuote = useRef(null),
    onQuote = useRef(onQuoteChange);
  onQuote.current = onQuoteChange;
  const viewportRef = useRef(windowChoice);
  function setWindow(next) {
    viewportRef.current = next;
    viewports.set(storageKey, next);
    setWindowChoice(next);
  }
  useEffect(() => {
    function persistWindow() {
      try {
        if (viewportRef.current)
          sessionStorage.setItem(
            storageKey + ".viewport",
            JSON.stringify(viewportRef.current),
          );
        else sessionStorage.removeItem(storageKey + ".viewport");
      } catch {}
    }
    window.addEventListener("pagehide", persistWindow);
    return () => {
      window.removeEventListener("pagehide", persistWindow);
      persistWindow();
    };
  }, [storageKey]);
  const commit = useCallback(
    (next) => {
      try {
        localStorage.setItem(storageKey, JSON.stringify(next));
      } catch {
        setError("无法保存本次图表设置。请检查浏览器的本地存储空间和权限。");
        return false;
      }
      setPrefs(next);
      setError("");
      return true;
    },
    [storageKey],
  );
  useEffect(() => {
    const query = window.matchMedia(roomQuery);
    const detect = () => setRoomy(query.matches);
    query.addEventListener("change", detect);
    const sync = (e) => {
      if (e.key === storageKey) {
        try {
          setPrefs(readPrefs(storageKey));
        } catch (err) {
          setError(err.message);
        }
      }
    };
    window.addEventListener("storage", sync);
    return () => {
      query.removeEventListener("change", detect);
      window.removeEventListener("storage", sync);
    };
  }, [storageKey]);
  const period = prefs.period,
    subs = useMemo(() => prefs.sub ?? defaultSubs(roomy), [prefs.sub, roomy]);
  const rows = useMemo(
    () => quoteRows(bars, signalDate, period),
    [bars, signalDate, period],
  );
  const groups = useMemo(
    () => groupsFor(rows, prefs, subs),
    [rows, prefs.main, prefs.personal, prefs.styles, subs],
  );
  const ids = groups.map((g) => g.id),
    layoutKey = JSON.stringify(ids.slice(1).sort());
  const weights = defaultWeights(groups),
    saved = prefs.heights[layoutKey];
  if (saved && ids.every((id) => Number.isFinite(saved[id]) && saved[id] > 0))
    ids.forEach((id, i) => {
      weights[i] = saved[id];
    });
  const sizes =
    temporary?.key === layoutKey
      ? temporary.sizes
      : fitHeights(weights, geometry.available);
  const n = rows.length,
    { start, count } = visibleWindow(
      rows,
      period,
      geometry.width,
      windowChoice,
    );
  const end = start + count - 1;
  const latest = rows.at(-1);
  const dateIndex = chosenDate
    ? rows.findIndex((r) => r.date >= chosenDate)
    : -1;
  const cursor = n ? clamp(dateIndex < 0 ? n - 1 : dateIndex, start, end) : 0;
  const cursorRow = rows[cursor],
    previousClose = rows[cursor - 1]?.close ?? null;
  useEffect(() => {
    const quote = cursorRow
      ? { name, securityId, period, row: cursorRow, previousClose }
      : null;
    const stamp = JSON.stringify(quote);
    if (lastQuote.current !== stamp) {
      lastQuote.current = stamp;
      onQuote.current?.(quote);
    }
  }, [name, securityId, period, cursorRow, previousClose]);
  useLayoutEffect(() => {
    const node = view.current;
    if (!node) return;
    const fixed = Array.from(node.querySelectorAll(".pc-fixed"));
    const measure = () => {
      const width = Math.max(1, node.clientWidth - AXIS_LEFT - AXIS_RIGHT);
      const available =
        node.clientHeight -
        fixed.reduce((sum, x) => sum + x.getBoundingClientRect().height, 0);
      setGeometry((g) =>
        g.width === width && Math.abs(g.available - available) < 0.05
          ? g
          : { width, available },
      );
    };
    const obs = new ResizeObserver(measure);
    [node, ...fixed].forEach((el) => obs.observe(el));
    measure();
    return () => obs.disconnect();
  }, [layoutKey, ids.join("|"), !!n]);
  function changeWindow(index, size) {
    setWindow(rememberWindow(rows, period, index, size));
  }
  function zoom(factor, anchor = cursor) {
    if (!n) return;
    const size = clamp(Math.round(count * factor), Math.min(n, 5), n),
      position = (anchor - start + 0.5) / count;
    changeWindow(anchor - position * size + 0.5, size);
    setDate(rows[anchor].date);
  }
  function pan(step) {
    if (n) changeWindow(start + step, count);
  }
  function select(i) {
    const next = clamp(i, 0, n - 1);
    if (next < start || next > end)
      changeWindow(next < start ? next : next - count + 1, count);
    setDate(rows[next].date);
  }
  function at(event, target) {
    const bounds = target.getBoundingClientRect();
    return (
      start +
      clamp(
        Math.floor(((event.clientX - bounds.left) * count) / bounds.width),
        0,
        count - 1,
      )
    );
  }
  const reset = () => {
    setWindow(null);
    setDate(null);
  };
  function keyboard(e) {
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    const index = {
      ArrowLeft: cursor - 1,
      ArrowRight: cursor + 1,
      Home: 0,
      End: n - 1,
    }[e.key];
    if (index != null) {
      e.preventDefault();
      select(index);
    } else if (["+", "=", "-", "0"].includes(e.key)) {
      e.preventDefault();
      if (e.key === "0") reset();
      else zoom(e.key === "-" ? 1.5 : 0.68);
    }
  }
  const dragHandlers = {
    onPointerDown(e) {
      if (e.button !== 0 || !e.isPrimary) return;
      const el = e.currentTarget;
      mouse.current = {
        id: e.pointerId,
        start,
        x: e.clientX,
        count,
        width: el.clientWidth,
        moved: false,
      };
      el.setPointerCapture(e.pointerId);
    },
    onPointerMove(e) {
      if (resizing.current) return;
      const drag = mouse.current;
      if (drag && drag.id === e.pointerId) {
        const dx = e.clientX - drag.x;
        if (Math.abs(dx) > 4 || drag.moved) {
          drag.moved = true;
          changeWindow(
            drag.start - Math.round((dx / drag.width) * drag.count),
            drag.count,
          );
        }
        return;
      }
      if (e.pointerType !== "touch") setDate(rows[at(e, e.currentTarget)].date);
    },
    onPointerUp(e) {
      if (mouse.current?.id !== e.pointerId) return;
      if (!mouse.current.moved) setDate(rows[at(e, e.currentTarget)].date);
      mouse.current = null;
    },
    onPointerCancel() {
      mouse.current = null;
    },
    onLostPointerCapture() {
      mouse.current = null;
    },
  };
  handlers.current = (e, el) => zoom(e.deltaY < 0 ? 0.68 : 1.5, at(e, el));
  useEffect(() => {
    const node = view.current;
    if (!node) return;
    let accum = 0,
      ts = 0;
    function wheel(e) {
      const el = e.target.closest(".pc-surface");
      if (!el || (!focus && !e.ctrlKey && !e.metaKey) || !e.deltaY) return;
      e.preventDefault();
      const now = performance.now();
      if (now - ts > 200 || Math.sign(accum) !== Math.sign(e.deltaY)) accum = 0;
      ts = now;
      accum +=
        e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 160 : 1);
      if (Math.abs(accum) >= 18) {
        handlers.current(e, el);
        accum = 0;
      }
    }
    node.addEventListener("wheel", wheel, { passive: false });
    return () => node.removeEventListener("wheel", wheel);
  }, [focus, !!n]);
  function storeSizes(list) {
    const sum = list.reduce((a, b) => a + b, 0),
      heights = { ...prefs.heights };
    heights[layoutKey] = Object.fromEntries(
      ids.map((id, i) => [id, list[i] / sum]),
    );
    commit({ ...prefs, heights });
    setTemporary(null);
  }
  function resetPair(i) {
    const defaults = defaultWeights(groups),
      pair = sizes[i] + sizes[i + 1];
    storeSizes(
      resizePair(
        sizes,
        i,
        (pair * defaults[i]) / (defaults[i] + defaults[i + 1]) - sizes[i],
      ),
    );
  }
  function separator(i) {
    const title =
      "调整" + groups[i].label + "与" + groups[i + 1].label + "高度";
    return (
      <button
        type="button"
        className="pc-grip pc-fixed"
        role="separator"
        aria-orientation="horizontal"
        aria-label={title}
        title="拖动或按上下键调整高度，双击或按 Home 复位"
        aria-valuemin={plotMinimum(i)}
        aria-valuemax={Math.round(sizes[i] + sizes[i + 1] - plotMinimum(i + 1))}
        aria-valuenow={Math.round(sizes[i])}
        onPointerDown={(e) => {
          if (e.button !== 0 || !e.isPrimary) return;
          e.preventDefault();
          e.currentTarget.focus({ preventScroll: true });
          e.currentTarget.setPointerCapture(e.pointerId);
          resizing.current = {
            pointer: e.pointerId,
            y: e.clientY,
            initial: sizes,
            i,
          };
        }}
        onPointerMove={(e) => {
          const r = resizing.current;
          if (r?.pointer !== e.pointerId || r.i !== i) return;
          setTemporary({
            key: layoutKey,
            sizes: resizePair(r.initial, i, e.clientY - r.y),
          });
        }}
        onPointerUp={(e) => {
          const r = resizing.current;
          if (r?.pointer !== e.pointerId) return;
          resizing.current = null;
          if (Math.abs(e.clientY - r.y) > 0.5)
            storeSizes(resizePair(r.initial, i, e.clientY - r.y));
          else setTemporary(null);
        }}
        onPointerCancel={() => {
          resizing.current = null;
          setTemporary(null);
        }}
        onLostPointerCapture={() => {
          if (resizing.current) {
            resizing.current = null;
            setTemporary(null);
          }
        }}
        onDoubleClick={() => resetPair(i)}
        onKeyDown={(e) => {
          if (!["Home", "ArrowUp", "ArrowDown"].includes(e.key)) return;
          e.preventDefault();
          if (e.key === "Home") resetPair(i);
          else
            storeSizes(
              resizePair(
                sizes,
                i,
                (e.key === "ArrowUp" ? -1 : 1) * (e.shiftKey ? 30 : 8),
              ),
            );
        }}
      />
    );
  }
  const ticks = dateTicks(rows.slice(start, start + count), geometry.width);
  return (
    <div className="pick-chart">
      <PickChartControls {...{ prefs, subs, groups, commit, storageKey }} />
      {error && (
        <div className="pc-error" role="alert">
          {error}
        </div>
      )}
      {!n ? (
        <p role="status" className="pc-empty">
          截至{signalDate || "所选日期"}，没有可用的行情记录。
        </p>
      ) : (
        <>
          <div className="pc-bar">
            <span className="pc-count">
              {period === "week" ? "周" : "日"} K · {count} / {n} 根
            </span>
            <label>
              读数
              <select
                aria-label="图表读数日期"
                value={cursor}
                onChange={(e) => select(+e.target.value)}
                onKeyDown={keyboard}
              >
                {rows.map((r, i) => (
                  <option key={r.date} value={i}>
                    {r.date}
                    {r.date === signalDate ? " · 信号日" : ""}
                  </option>
                ))}
              </select>
            </label>
            <span className="pc-zoom">
              {[
                [
                  "向前",
                  () => pan(-Math.max(1, Math.round(count * 0.5))),
                  !start,
                ],
                [
                  "向后",
                  () => pan(Math.max(1, Math.round(count * 0.5))),
                  end >= n - 1,
                ],
                ["放大", () => zoom(0.68), count <= Math.min(5, n)],
                ["缩小", () => zoom(1.5), count >= n],
                ["恢复默认", reset, !windowChoice && cursor === n - 1],
              ].map(([t, fn, off]) => (
                <button type="button" key={t} disabled={off} onClick={fn}>
                  {t}
                </button>
              ))}
            </span>
          </div>
          <div className="pc-facts">
            <span>{basisLabel} · 元</span>
            <span className="pc-up">□ 收高</span>
            <span className="pc-down">■ 收低</span>
            <span>— 平收</span>
            {signalDate && latest.date < signalDate && (
              <span>
                信号日 {signalDate} · 最近已存行情 {latest.date}
              </span>
            )}
            {period === "week" && (
              <span>周线仅含已保存交易日，截至 {latest.date}</span>
            )}
          </div>
          <div ref={view} className="pc-viewport">
            {groups.map((group, i) => (
              <Fragment key={group.id}>
                {i > 0 && separator(i - 1)}
                <PickChartPane
                  {...{
                    group,
                    rows,
                    start,
                    count,
                    cursor,
                    signalDate,
                    dragHandlers,
                  }}
                  height={sizes[i]}
                />
              </Fragment>
            ))}
            <div
              className={
                "pc-dates pc-fixed" +
                (geometry.width < 115 && ticks.length > 1
                  ? " pc-dates-narrow"
                  : "")
              }
              aria-label="交易日期"
            >
              {ticks.map((offset, j) => {
                const r = rows[start + offset],
                  isLast = j === ticks.length - 1,
                  day = j === 0 ? r.source_dates[0] : r.date;
                return (
                  <time
                    key={offset}
                    dateTime={day}
                    className={j === 0 ? "pc-first" : isLast ? "pc-last" : ""}
                    style={
                      j !== 0 && !isLast
                        ? { left: ((offset + 0.5) * 100) / count + "%" }
                        : undefined
                    }
                  >
                    {isLast && r.date === signalDate ? "信号日 " : ""}
                    {geometry.width < 190 ? day.slice(5) : day}
                  </time>
                );
              })}
            </div>
          </div>
          <details className="pc-help">
            <summary>图表操作与读数</summary>
            <p>
              拖动图面平移，局部全屏中用滚轮缩放，普通页面按住 Ctrl 或 ⌘
              滚轮缩放。读数日期支持左右键、Home、End，＋或－缩放，0
              复位。拖动图间横条改变相邻图高，也可按上下键，双击或 Home
              恢复这两图比例。缺少行情或预热历史时用「—」表示。
            </p>
          </details>
        </>
      )}
    </div>
  );
}
export default function PickChart(props) {
  return <Chart key={props.workspaceKey || "local"} {...props} />;
}
