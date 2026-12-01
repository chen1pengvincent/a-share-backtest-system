import React, {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useRead } from "./WorkbenchRead.jsx";
import PickChart from "./PickChart.jsx";
import { quoteRows } from "./PickChartModel.js";
import "./DailyStrategyPicks.css";

const BASE = "/daily-strategy-picks";
const BASIS = { raw: "不复权原价", forward: "前复权", backward: "后复权" };
const EMPTY = [];
const query = (path, params) => path + "?" + new URLSearchParams(params);
const number = (v, n = 4) =>
  v === null || v === undefined || v === "" || !Number.isFinite(Number(v))
    ? "—"
    : Number(v).toLocaleString("zh-CN", { maximumFractionDigits: n });
const percent = (v) =>
  v === null || v === undefined ? "—" : number(Number(v) * 100, 3) + "%";
const versionName = (v) =>
  v.name +
  (v.source === "template"
    ? " · 模板"
    : " · " + String(v.version).slice(0, 10));
function stored(key) {
  try {
    return JSON.parse(localStorage.getItem(key)) || {};
  } catch {
    return {};
  }
}
function Status({ failure, children, onRetry }) {
  return (
    <div
      className={"sp-state" + (failure ? " sp-failed" : "")}
      role={failure ? "alert" : "status"}
    >
      {children}
      {failure && onRetry && <button onClick={onRetry}>重试</button>}
    </div>
  );
}
function evidence(row, spec) {
  if (!row) return "";
  const v = row.indicators || {},
    mark = spec?.entry || {};
  if (
    v.entry_value != null &&
    ["price_above_ma", "momentum"].includes(spec.kind)
  ) {
    const scope =
      mark.window +
      " 个交易日" +
      (spec.kind === "momentum" ? "区间涨幅" : "均线偏离");
    const passes = Number(v.entry_value) > Number(mark.threshold);
    return (
      scope +
      " " +
      percent(v.entry_value) +
      (passes ? "，高于" : "，未高于") +
      "阈值 " +
      percent(mark.threshold) +
      "。"
    );
  }
  if (v.bbi != null && v.ma60 != null && v.j != null)
    return (
      "BBI " +
      number(v.bbi) +
      "，MA60 " +
      number(v.ma60) +
      "，J " +
      number(v.j) +
      "。入选条件为 BBI 高于 MA60 且 J 小于 " +
      number(mark.j_threshold) +
      "。"
    );
  return row.reason || "该版本未提供额外说明。";
}
function QuoteRail({ id, hidden, row, result, chart, quote }) {
  const matchingQuote =
    row &&
    quote?.securityId === row.security_id &&
    quote.row?.date <= result?.date
      ? quote
      : null;
  const period = matchingQuote?.period || "day";
  const raw = useMemo(() => {
    if (!chart) return [];
    return quoteRows(
      chart.rows.map((r) => ({
        ...r,
        ...Object.fromEntries(
          ["open", "high", "low", "close"].map((k) => [
            k,
            r.status === "suspended" ? null : (r["raw_" + k] ?? r[k]),
          ]),
        ),
      })),
      result?.date,
      period,
    );
  }, [chart, result?.date, period]);
  const hover = matchingQuote?.row?.date;
  const loc = hover ? raw.findIndex((r) => r.date === hover) : raw.length - 1;
  const bar = raw[loc],
    previous = raw[loc - 1]?.close;
  const diff = bar?.close != null && previous > 0 ? bar.close - previous : null;
  const signed = (v, n = 2) =>
    v === null || v === undefined ? "—" : (v > 0 ? "+" : "") + number(v, n);
  const info = chart?.facts || {};
  return (
    <section
      id={id}
      hidden={hidden}
      className="sp-quote"
      aria-label="行情与入选依据"
    >
      {row ? (
        <>
          <h2>
            {row.name} <small>{row.code}</small>
          </h2>
          <div className="sp-quote-top">
            <div>
              <div className="sp-quote-time">
                {period === "week" ? "周 K 收盘" : "日 K 收盘"} · 原价 ·{" "}
                {bar?.date || "—"}
              </div>
              <strong
                className="sp-close"
                data-change={diff > 0 ? "up" : diff < 0 ? "down" : "flat"}
              >
                {number(bar?.close, 2)}
              </strong>{" "}
              元
              <p className="sp-change">
                {period === "week" ? "较前周收盘" : "较前日收盘"} {signed(diff)}{" "}
                元 ·{" "}
                {diff === null ? "—" : signed((diff / previous) * 100) + "%"}
              </p>
            </div>
            <dl>
              {[
                ["开盘", number(bar?.open, 2)],
                ["最高", number(bar?.high, 2)],
                ["最低", number(bar?.low, 2)],
                ["前收", number(previous, 2)],
                ["成交量", number(bar?.volume, 0) + " 股"],
                ["成交额", number(bar?.amount, 2) + " 元"],
              ].map(([label, value]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>{value}</dd>
                </div>
              ))}
            </dl>
          </div>
          <section>
            <h3>入选依据</h3>
            <small>
              策略交易日 {result.date} · {versionName(result.asset)}
            </small>
            <p>{evidence(row, result.definition)}</p>
            <p>
              候选排名 {row.rank} / {result.picks.length}
              {row.target_weight != null
                ? "，目标权重 " + percent(row.target_weight)
                : ""}
              。
            </p>
            {row.layers.map((layer, i) => (
              <p key={i}>
                因子{" "}
                {layer.name ||
                  layer.factor?.name ||
                  String(layer.version || "").slice(0, 10)}{" "}
                ·{" "}
                {layer.uses
                  .map(
                    (u) =>
                      ({
                        filter: "筛选",
                        rank: "排序",
                        position: "仓位",
                        display: "展示",
                        exit: "退出",
                      })[u] || u,
                  )
                  .join("、")}{" "}
                · {number(layer.factor?.value)}
                {layer.reason ? " · " + layer.reason : ""}
              </p>
            ))}
            <details>
              <summary>查看候选原始证据</summary>
              <pre>{JSON.stringify(row, null, 2)}</pre>
            </details>
          </section>
          {Object.keys(info).length > 0 && (
            <details className="sp-facts">
              <summary>选股日估值与换手</summary>
              <small>{result.date} · 数据版本中的供应商每日指标</small>
              <dl>
                {[
                  ["换手率", info.turnover_rate, "%"],
                  ["市盈率 TTM", info.pe_ttm_provider, " 倍"],
                  ["市净率", info.pb_ratio, " 倍"],
                  [
                    "总市值",
                    info.total_mv != null ? info.total_mv / 1e8 : null,
                    " 亿元",
                  ],
                ].map(([k, v, u]) => (
                  <div key={k}>
                    <dt>{k}</dt>
                    <dd>
                      {number(v)}
                      {v != null ? u : ""}
                    </dd>
                  </div>
                ))}
              </dl>
            </details>
          )}
        </>
      ) : (
        <p>选中候选后可查看该股的行情和逐股依据。</p>
      )}
    </section>
  );
}

function Grip({ side, metrics, onChange }) {
  const drag = useRef(null),
    value = metrics[side],
    limit = metrics[side + "Max"],
    min = metrics[side + "Min"];
  const write = (n) =>
    onChange(side, Math.min(limit, Math.max(min, n)) / metrics.width);
  return (
    <div
      className={"sp-grip sp-grip-" + side}
      role="separator"
      aria-label={(side === "left" ? "候选栏" : "行情资料栏") + "宽度"}
      tabIndex={0}
      aria-orientation="vertical"
      aria-valuenow={Math.round(value)}
      aria-valuemin={Math.round(min)}
      aria-valuemax={Math.round(limit)}
      onPointerDown={(e) => {
        if (!e.isPrimary || e.button !== 0) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        drag.current = { x: e.clientX, value };
        e.preventDefault();
      }}
      onPointerMove={(e) => {
        if (drag.current)
          write(
            drag.current.value +
              (e.clientX - drag.current.x) * (side === "left" ? 1 : -1),
          );
      }}
      onLostPointerCapture={() => {
        drag.current = null;
      }}
      onPointerUp={(e) => {
        if (e.currentTarget.hasPointerCapture(e.pointerId))
          e.currentTarget.releasePointerCapture(e.pointerId);
      }}
      onDoubleClick={() => onChange(side, null)}
      onKeyDown={(e) => {
        const n = { ArrowRight: 16, ArrowLeft: -16 }[e.key];
        if (n) {
          e.preventDefault();
          write(value + n * (side === "left" ? 1 : -1));
        } else if (e.key === "Home") {
          e.preventDefault();
          onChange(side, null);
        }
      }}
    />
  );
}
function Exclusions({ rows, definition }) {
  const [search, setSearch] = useState(""),
    [limit, setLimit] = useState(30);
  const matches = rows.filter((r) =>
    (r.code + " " + r.name + " " + r.reason).includes(search.trim()),
  );
  return (
    <details className="sp-excluded">
      <summary>未入选与资料不足 · {rows.length} 只</summary>
      <input
        aria-label="搜索未入选证券"
        placeholder="搜索代码、名称或原因"
        value={search}
        onChange={(e) => {
          setSearch(e.target.value);
          setLimit(30);
        }}
      />
      <ul>
        {matches.slice(0, limit).map((r) => (
          <li key={r.security_id}>
            <strong>
              {r.name} <small>{r.code}</small>
            </strong>
            <span>
              {r.reason}
              {r.indicators?.entry_value != null
                ? " · " + evidence(r, definition)
                : ""}
            </span>
          </li>
        ))}
      </ul>
      {!matches.length && <p>没有匹配的证券。</p>}
      {matches.length > limit && (
        <button onClick={() => setLimit(limit + 50)}>再看 50 只</button>
      )}
    </details>
  );
}
export default function DailyStrategyPicks({
  onNavigate,
  strategyId,
  datasetId,
  date,
  recordId,
}) {
  const [cfg, setCfg] = useState(null),
    [prefs, setPrefs] = useState({}),
    [retry, bump] = useState(0),
    [quote, setQuote] = useState(null);
  const [focus, setFocus] = useState(false),
    [width, setWidth] = useState(1100),
    [showMobileRail, setMobileRail] = useState(false);
  const root = useRef(null),
    board = useRef(null),
    focusButton = useRef(null),
    keyRef = useRef(""),
    list = useRef(null);
  const boot = useRead(BASE + "/options", retry);
  useEffect(() => {
    const o = boot.value;
    if (!o) return;
    const key = "ashare.daily-picks." + o.workspace_key,
      prev = stored(key);
    keyRef.current = key;
    setPrefs(prev.layout || {});
    const choices = o.strategies.filter((s) => s.source !== "legacy"),
      id = strategyId || prev.strategy || choices[0]?.id;
    const source = datasetId || prev.dataset || o.dataset_id || "";
    const record =
      strategyId || datasetId || date
        ? recordId || ""
        : (recordId ?? prev.record ?? "");
    setCfg({
      strategy: id || "",
      dataset: source,
      date: date || prev.date || "",
      record,
      stock: prev.stock || "",
      basis: BASIS[prev.basis] ? prev.basis : "raw",
    });
  }, [boot.value, strategyId, datasetId, date, recordId]);
  useEffect(() => {
    if (!cfg || !keyRef.current) return;
    try {
      localStorage.setItem(
        keyRef.current,
        JSON.stringify({ ...cfg, layout: prefs }),
      );
    } catch {}
  }, [cfg, prefs]);
  const change = (patch) => setCfg((c) => ({ ...c, ...patch }));
  const otherUrl =
    cfg && cfg.dataset !== boot.value?.dataset_id && cfg.dataset
      ? query(BASE + "/options", { dataset_id: cfg.dataset })
      : "";
  const other = useRead(otherUrl, retry);
  const options =
    cfg?.dataset === boot.value?.dataset_id ? boot.value : other.value;
  const days = options?.calendar || EMPTY,
    day = cfg?.date || days.at(-1) || "";
  const saved = Boolean(cfg?.record),
    valid = days.includes(day);
  const scanUrl = cfg
    ? saved
      ? BASE + "/records/" + encodeURIComponent(cfg.record)
      : valid && cfg.strategy && cfg.dataset
        ? query(BASE + "/scan", {
            strategy_id: cfg.strategy,
            dataset_id: cfg.dataset,
            date: day,
          })
        : ""
    : "";
  const scan = useRead(scanUrl, retry),
    result = scan.value;
  const picks = result?.picks || EMPTY,
    selected = picks.find((r) => r.security_id === cfg?.stock) || picks[0];
  const chartUrl = selected
    ? saved
      ? query(BASE + "/records/" + encodeURIComponent(cfg.record) + "/chart", {
          security_id: selected.security_id,
          basis: cfg.basis,
        })
      : query(BASE + "/chart", {
          dataset_id: result.dataset_id,
          date: result.date,
          security_id: selected.security_id,
          fingerprint: result.fingerprint,
          basis: cfg.basis,
        })
    : "";
  const chart = useRead(chartUrl, retry);
  const latestChart = useRef(null);
  const chartKey = JSON.stringify([scanUrl, chartUrl, retry]);
  latestChart.current = chartKey;
  const visibleQuote =
    chart.value && quote?.key === chartKey ? quote.value : null;
  useLayoutEffect(() => {
    if (!board.current) return;
    const el = board.current;
    const observer = new ResizeObserver(() => setWidth(el.clientWidth));
    observer.observe(el);
    setWidth(el.clientWidth);
    return () => observer.disconnect();
  }, [Boolean(cfg), Boolean(boot.value)]);
  useEffect(() => {
    if (!focus) return;
    const cb = (e) => {
      if (e.key === "Escape") {
        setFocus(false);
        if (document.fullscreenElement === root.current)
          document.exitFullscreen()?.catch(() => {});
      }
    };
    const stopped = () => {
      if (!document.fullscreenElement) setFocus(false);
    };
    document.addEventListener("keydown", cb);
    document.addEventListener("fullscreenchange", stopped);
    return () => {
      document.removeEventListener("keydown", cb);
      document.removeEventListener("fullscreenchange", stopped);
      focusButton.current?.focus({ preventScroll: true });
    };
  }, [focus]);
  const toggleFocus = () => {
    if (focus) {
      setFocus(false);
      if (document.fullscreenElement === root.current)
        document.exitFullscreen()?.catch(() => {});
    } else {
      setFocus(true);
      root.current?.requestFullscreen?.().catch(() => {});
    }
  };
  const wide = width >= 960,
    open = wide ? prefs.rightOpen !== false : showMobileRail;
  const centerMin = Math.min(400, width * 0.56),
    leftMin = Math.min(145, width * 0.22),
    rightMin = 188;
  const maxLeft = Math.max(
    leftMin,
    Math.min(
      width * 0.34,
      width - (wide && open ? rightMin : 0) - centerMin - 16,
    ),
  );
  const clamp = (n, min, max) => Math.max(min, Math.min(n, max));
  const left = clamp(width * (prefs.left ?? 0.16), leftMin, maxLeft),
    rightMax = Math.max(
      rightMin,
      Math.min(width * 0.37, width - left - centerMin - 16),
    );
  const right = clamp(width * (prefs.right ?? 0.2), rightMin, rightMax);
  const metrics = {
    width,
    left,
    right,
    leftMin,
    rightMin,
    leftMax: Math.max(
      leftMin,
      Math.min(maxLeft, width - (wide && open ? right : 0) - centerMin - 16),
    ),
    rightMax,
  };
  const setSize = (side, value) => setPrefs((p) => ({ ...p, [side]: value }));
  const moveStock = (e) => {
    let i = picks.findIndex((p) => p.security_id === selected?.security_id);
    if (e.key === "ArrowDown") i++;
    else if (e.key === "ArrowUp") i--;
    else if (e.key === "Home") i = 0;
    else if (e.key === "End") i = picks.length - 1;
    else return;
    e.preventDefault();
    i = clamp(i, 0, picks.length - 1);
    if (picks[i]) {
      change({ stock: picks[i].security_id });
      list.current?.querySelectorAll("button")[i]?.focus();
    }
  };
  const navigate = (page, params) => onNavigate?.(page, params);
  if (!cfg || !boot.value)
    return (
      <Status failure={boot.error} onRetry={() => bump((v) => v + 1)}>
        {boot.error || "正在读取可用的策略与行情…"}
      </Status>
    );
  const choices = boot.value.strategies,
    datasets = boot.value.datasets,
    records = boot.value.records;
  const present = choices.some((s) => s.id === cfg.strategy),
    available = datasets.some((s) => s.id === cfg.dataset);
  const toggleRail = () =>
    wide ? setPrefs((p) => ({ ...p, rightOpen: !open })) : setMobileRail(!open);
  const onRetry = () => bump((v) => v + 1);
  return (
    <div ref={root} className={"daily-picks" + (focus ? " sp-focused" : "")}>
      <header className="sp-controls">
        <h1>每日策略选股</h1>
        {(records.length > 0 || saved) && (
          <label>
            查看来源
            <select
              aria-label="查看来源"
              value={cfg.record}
              onChange={(e) => change({ record: e.target.value, stock: "" })}
            >
              <option value="">独立筛选</option>
              {saved && !records.some((r) => r.id === cfg.record) && (
                <option value={cfg.record}>指定的每日记录</option>
              )}
              {records.map((r) => (
                <option key={r.id} value={r.id}>
                  账户记录 · {r.date} · {r.account_id}
                </option>
              ))}
            </select>
          </label>
        )}
        {!saved ? (
          <>
            <label>
              策略版本
              <select
                value={cfg.strategy}
                onChange={(e) =>
                  change({ strategy: e.target.value, stock: "" })
                }
                aria-label="策略版本"
              >
                {!present && <option value={cfg.strategy}>原版本不可用</option>}
                {choices.map((s) => (
                  <option
                    key={s.id}
                    value={s.id}
                    disabled={s.source === "legacy"}
                  >
                    {versionName(s)}
                    {s.source === "legacy" ? " · 原快照引擎" : ""}
                  </option>
                ))}
              </select>
            </label>
            <label>
              行情版本
              <select
                aria-label="行情版本"
                value={cfg.dataset}
                onChange={(e) =>
                  change({ dataset: e.target.value, date: "", stock: "" })
                }
              >
                {!available && (
                  <option value={cfg.dataset}>原行情不可用</option>
                )}
                {datasets.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name} · {d.securities} 只 · 至 {d.end}
                  </option>
                ))}
              </select>
            </label>
            <label>
              策略交易日
              <input
                aria-label="策略交易日"
                type="date"
                value={day}
                min={days[0]}
                max={days.at(-1)}
                onChange={(e) => change({ date: e.target.value, stock: "" })}
              />
            </label>
            <div className="sp-step">
              {[-1, 1].map((n) => (
                <button
                  key={n}
                  aria-label={n < 0 ? "前一交易日" : "后一交易日"}
                  disabled={!valid || !days[days.indexOf(day) + n]}
                  onClick={() =>
                    change({ date: days[days.indexOf(day) + n], stock: "" })
                  }
                >
                  {n < 0 ? "‹" : "›"}
                </button>
              ))}
            </div>
          </>
        ) : (
          result && (
            <span>
              {result.date} · {result.asset.name}
            </span>
          )
        )}
        <div className="sp-actions">
          <button
            aria-controls="picks-quotes"
            aria-expanded={open}
            onClick={toggleRail}
          >
            行情与依据
          </button>
          <button ref={focusButton} aria-pressed={focus} onClick={toggleFocus}>
            {focus ? "退出全屏" : "局部全屏"}
          </button>
        </div>
      </header>
      <div
        className="sp-content"
        ref={board}
        data-wide={wide}
        data-rail={open}
        style={{ "--sp-left": left + "px", "--sp-right": right + "px" }}
      >
        <section className="sp-list" aria-label="当日入选股票">
          <h2>
            当日候选 <b>{result ? picks.length : "—"}</b>
          </h2>
          <div ref={list} className="sp-stocks" onKeyDown={moveStock}>
            {picks.map((r) => (
              <button
                key={r.security_id}
                aria-pressed={r === selected}
                tabIndex={r === selected ? 0 : -1}
                onClick={() => change({ stock: r.security_id })}
              >
                <span className="sp-rank">{r.rank}</span>
                <strong>
                  {r.name}
                  <small>{r.code}</small>
                </strong>
                <span
                  className="sp-list-quote"
                  title="当日原价收盘、较前一交易日原价收盘涨跌"
                >
                  {number(r.close, 2)}
                  <small
                    data-move={
                      r.change > 0 ? "up" : r.change < 0 ? "down" : "flat"
                    }
                  >
                    {r.change > 0 ? "+" : ""}
                    {percent(r.change)}
                  </small>
                </span>
              </button>
            ))}
          </div>
        </section>
        <Grip side="left" metrics={metrics} onChange={setSize} />
        <section className="sp-center" aria-label="个股行情">
          {scan.error || other.error ? (
            <Status failure onRetry={onRetry}>
              {scan.error || other.error}
            </Status>
          ) : !saved && !available ? (
            <Status>
              此行情版本不可用。
              <button onClick={() => navigate("data")}>查看数据与任务</button>
            </Status>
          ) : !saved && !present ? (
            <Status>
              该策略版本不可用，请重新选择。
              <button onClick={() => navigate("assets", { type: "strategy" })}>
                查看策略库
              </button>
            </Status>
          ) : (scanUrl && !scan.value) || (otherUrl && !other.value) ? (
            <Status>
              正在读取{saved ? "冻结记录" : "策略当日的判断与候选"}…
            </Status>
          ) : !saved && !valid ? (
            <Status>
              该日不在此行情版本的交易日历内。请选择 {days[0]} 至 {days.at(-1)}{" "}
              的交易日。
            </Status>
          ) : result && !selected ? (
            <Status>
              {result.date} 没有入选股票。
              {result.missing_count > 0 &&
                result.missing_count + " 只缺少必要资料。"}
              {result.warmup_count > 0 &&
                result.warmup_count + " 只尚无足够交易日计算指标。"}
              在下方可查看逐股依据。
            </Status>
          ) : selected ? (
            <>
              <div className="sp-chart-title">
                <h2>
                  {selected.name} <small>{selected.code}</small>
                </h2>
                <label>
                  价格口径{" "}
                  <select
                    aria-label="价格口径"
                    value={cfg.basis}
                    onChange={(e) => change({ basis: e.target.value })}
                  >
                    {Object.entries(BASIS).map(([id, title]) => (
                      <option value={id} key={id}>
                        {title}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              {chart.error ? (
                <Status failure onRetry={onRetry}>
                  {chart.error}
                </Status>
              ) : chart.value ? (
                <PickChart
                  key={chartKey}
                  bars={chart.value.rows}
                  name={selected.name}
                  securityId={selected.security_id}
                  signalDate={result.date}
                  workspaceKey={boot.value.workspace_key}
                  focus={focus}
                  basisLabel={BASIS[cfg.basis]}
                  onQuoteChange={(q) => {
                    if (latestChart.current === chartKey)
                      setQuote({ key: chartKey, value: q });
                  }}
                />
              ) : (
                <Status>正在读取该股票截至选股日的行情…</Status>
              )}
            </>
          ) : null}
        </section>
        {open && wide && (
          <Grip side="right" metrics={metrics} onChange={setSize} />
        )}
        <QuoteRail
          id="picks-quotes"
          hidden={!open}
          result={result}
          row={selected}
          chart={chart.value}
          quote={visibleQuote}
        />
      </div>
      {result && (
        <footer className="sp-evidence">
          <div className="sp-origin">
            {saved
              ? "账户冻结记录 · " + result.account_id
              : "独立筛选 · 空持仓、初始状态、初始现金 " +
                number(result.cash, 0) +
                " 元"}{" "}
            · {result.date}
            {result.missing_count > 0 &&
              " · " + result.missing_count + " 只资料不足"}
            {result.warmup_count > 0 &&
              " · " + result.warmup_count + " 只预热不足"}
            {result.source_warning && " · " + result.source_warning}
            {saved && result.review_required && " · 原记录有后续更正待核对"}
          </div>
          <details>
            <summary>本次版本与选股口径</summary>
            <p>
              {saved
                ? "按原账户保存的策略、行情、宏观放行和持仓状态读取候选。"
                : "在所选行情版本内，只向策略提供截至交易日的数据。按最新历史资料探索，使用独立宏观模式，从空状态评估一次。依赖连续状态的策略请查看对应账户原记录。"}
            </p>
            <p>
              名单是引擎给出的排序候选。计划编制还会考虑资金、持仓上限、单日买入上限和执行条件。
            </p>
            <dl>
              <dt>策略版本</dt>
              <dd>
                {result.asset.id} · {result.strategy_version}
              </dd>
              <dt>行情版本</dt>
              <dd>{result.dataset_identity}</dd>
              {result.record_id && (
                <>
                  <dt>原记录</dt>
                  <dd>{result.record_id}</dd>
                </>
              )}
            </dl>
          </details>
          {result.excluded.length > 0 && (
            <Exclusions
              key={scanUrl}
              rows={result.excluded}
              definition={result.definition}
            />
          )}
        </footer>
      )}
    </div>
  );
}
