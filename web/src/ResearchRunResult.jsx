import { ResearchReportDownload } from "./ResearchReportDownload.jsx";
import React, { useEffect, useRef, useState } from "react";
import * as echarts from "echarts/core";
import { LineChart } from "echarts/charts";
import {
  GridComponent,
  TooltipComponent,
  LegendComponent,
  DataZoomComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import { api } from "./api.js";
import { DailyRunDetails } from "./DailyRunDetails.jsx";
import { DailyFactorTrace } from "./DailyResearchChart.jsx";
import { labelVersion, MODES } from "./ResearchRuns.jsx";
echarts.use([
  LineChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  DataZoomComponent,
  CanvasRenderer,
]);

const statuses = {
  completed: "已完成",
  failed: "失败",
  blocked: "需要补数据",
  interrupted: "已中断",
  cancelled: "已停止",
  cancelling: "正在停止",
  running: "计算中",
  queued: "已排队",
  not_started: "尚未运行",
  partial: "部分样本可用",
  insufficient_samples: "样本不足",
  known: "已知",
  mature: "已成熟",
};
const roles = {
  base: "基础策略",
  factor_strategy: "策略 + 因子",
  with_macro: "策略 + 因子 + 宏观时段",
  factor: "独立因子",
};
const state = (s) => statuses[s] || s;
const num = (v) =>
  v == null
    ? "—"
    : Number(v).toLocaleString("zh-CN", { maximumFractionDigits: 5 });
const pct = (v) => (v == null ? "—" : (Number(v) * 100).toFixed(2) + "%");
const metrics = {
  total_return: "累计收益",
  max_drawdown: "最大回撤",
  sharpe: "夏普",
  win_rate: "胜率",
  closed_positions: "已平仓",
  total_transaction_fees: "交易费用（元）",
};
const metric = (k, v) =>
  ["total_return", "max_drawdown", "win_rate"].includes(k) ? pct(v) : num(v);
const active = (s) => ["queued", "running", "cancelling"].includes(s);

function Table({ headers, rows }) {
  return (
    <div className="rr-table">
      <table>
        <thead>
          <tr>
            {headers.map((h, i) => (
              <th key={i}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {r.map((v, j) => (
                <td key={j}>{v ?? "—"}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
function Lines({ dates, lines, title }) {
  const el = useRef(null);
  useEffect(() => {
    if (!el.current || !dates.length) return;
    const chart = echarts.init(el.current);
    chart.setOption({
      color: ["#267053", "#ae5f26", "#4c78a8", "#966294", "#64794e"],
      grid: { top: 49, left: 65, right: 24, bottom: 65 },
      tooltip: {
        trigger: "axis",
        valueFormatter: (v) =>
          v == null ? "缺少行情" : Number(v).toFixed(2) + "%",
      },
      legend: { type: "scroll", top: 2 },
      xAxis: { type: "category", data: dates },
      yAxis: {
        type: "value",
        scale: true,
        axisLabel: { formatter: "{value}%" },
      },
      dataZoom: [{ type: "inside" }, { type: "slider", height: 18, bottom: 6 }],
      series: lines.map((l) => ({
        type: "line",
        name: l.name,
        data: l.data,
        connectNulls: false,
        showSymbol: dates.length < 40,
        symbolSize: 4,
      })),
    });
    const obs = new ResizeObserver(() => chart.resize());
    obs.observe(el.current);
    return () => {
      obs.disconnect();
      chart.dispose();
    };
  }, [dates, lines]);
  return <div ref={el} className="rr-chart" role="img" aria-label={title} />;
}
export function Observation({ value }) {
  const { dates, series } = value;
  return (
    <section className="rr-section">
      <h2>区间走势</h2>
      <p>
        {dates[0]} 至 {dates.at(-1)} · {dates.length} 个交易日
      </p>
      <Lines
        dates={dates}
        lines={series.map((s) => ({
          name: s.name,
          data: s.points.map((p) => (p.change == null ? null : p.change * 100)),
        }))}
        title="所选证券及指数从首日收盘起的累计涨跌"
      />
      <Table
        headers={[
          "观察对象",
          "起点",
          "终点",
          "区间涨跌",
          value.reference
            ? "相对" + value.reference + "（百分点）"
            : "相对指数",
          "缺数据日",
        ]}
        rows={series.map((s) => [
          s.name + " · " + s.code,
          num(s.start_value) + " " + s.unit,
          num(s.end_value) + " " + s.unit,
          pct(s.change),
          s.excess == null ? "—" : (s.excess * 100).toFixed(2),
          s.missing_days,
        ])}
      />
      <p className="rr-note">{value.basis}</p>
      <details>
        <summary>按交易日查原价与点位</summary>
        <Table
          headers={[
            "交易日",
            ...series.map((s) => s.name + "（" + s.unit + "）"),
          ]}
          rows={dates.map((d, i) => [
            d,
            ...series.map((s) => num(s.points[i].raw)),
          ])}
        />
      </details>
    </section>
  );
}

function FactorDetails({ record, child }) {
  const r = child.factor_result;
  const [day, setDay] = useState(record.start),
    [filter, setFilter] = useState(""),
    [offset, setOffset] = useState(0);
  const [data, setData] = useState(null),
    [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    setData(null);
    setError("");
    const q = new URLSearchParams({ day, offset, limit: 50, security: filter });
    api("/research-runs/" + record.id + "/factor-day?" + q)
      .then((v) => {
        if (live) setData(v);
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [record.id, day, offset, filter]);
  const diag = r.diagnostics.daily.find((v) => v.date === day),
    groups = diag?.groups || [];
  return (
    <section className="rr-section">
      <h2>因子分组与逐股原值</h2>
      <p>
        {r.row_count} 个股票日 · 有效排名相关日 {r.diagnostics.valid_ic_dates}{" "}
        天 · 平均排名相关性 {num(r.diagnostics.mean_rank_ic)}
      </p>
      <p className="rr-note">
        分组收益是后续收益标签的均值。
        {r.scope_evidence_missing ? "该版本缺少完整全市场资格证据。" : ""}
      </p>
      <div className="rr-grid">
        <label>
          诊断日期
          <select
            value={day}
            onChange={(e) => {
              setDay(e.target.value);
              setOffset(0);
            }}
          >
            {r.diagnostics.daily.map((d) => (
              <option key={d.date}>{d.date}</option>
            ))}
          </select>
        </label>
        <label>
          筛选股票代码
          <input
            type="search"
            value={filter}
            onChange={(e) => {
              setFilter(e.target.value);
              setOffset(0);
            }}
          />
        </label>
      </div>
      <p>
        有效样本 {diag?.valid_samples ?? 0} · 当日排名相关性{" "}
        {num(diag?.rank_ic)} · 最高组减最低组 {pct(diag?.high_minus_low)}
      </p>
      {groups.length > 0 ? (
        <Table
          headers={["因子分组", "样本", "平均后续涨跌"]}
          rows={groups.map((g) => [
            "第 " + g.group + " 组",
            g.count,
            pct(g.mean_label_return),
          ])}
        />
      ) : (
        <p>本日有效样本不足，分组结果空缺。</p>
      )}
      {error && <p role="alert">{error}</p>}
      {!data && !error && <p role="status">读取本次保存的因子原值…</p>}
      {data && (
        <>
          <Table
            headers={[
              "证券",
              "当日因子",
              "后续收益",
              "所在组",
              "覆盖或缺失原因",
            ]}
            rows={data.rows.map((x) => [
              x.security_label || x.security_id,
              num(x.factor_value),
              pct(x.label_value),
              x.group ?? "—",
              x.factor_reason || x.label_reason || state(x.factor_status),
            ])}
          />
          <div className="rr-row">
            <span>共 {data.total} 项</span>
            <button
              className="button text"
              disabled={!offset}
              onClick={() => setOffset(offset - 50)}
            >
              上一页
            </button>
            <button
              className="button text"
              disabled={offset + 50 >= data.total}
              onClick={() => setOffset(offset + 50)}
            >
              下一页
            </button>
          </div>
        </>
      )}
      {r.label_split && (
        <details>
          <summary>查看时间分段与标签剔除证据</summary>
          <pre>{JSON.stringify(r.label_split, null, 2)}</pre>
        </details>
      )}
      <DailyFactorTrace run={child} />
    </section>
  );
}

function Difference({ value, caption }) {
  const d = value.first_decision_difference,
    t = value.first_trade_difference;
  return (
    <div className="rr-section">
      <h3>{caption}</h3>
      <p>
        {value.interpretation}
        {value.macro_window_changed ? " 本次改变了宏观放行时段。" : ""}
      </p>
      <Table
        headers={["指标", "第一项", "第二项", "第二项减第一项"]}
        rows={Object.entries(value.metrics).map(([k, v]) => [
          metrics[k] || k,
          metric(k, v.left),
          metric(k, v.right),
          metric(k, v.right_minus_left),
        ])}
      />
      <p>
        首次候选差异　
        {d
          ? (d.left_date || d.right_date) +
            " · 第 " +
            d.rank +
            " 名 · " +
            (d.left?.[0] || "无候选") +
            " → " +
            (d.right?.[0] || "无候选")
          : "保存的候选顺序及目标比例中未发现差异。"}
      </p>
      <p>
        首次成交差异　
        {t
          ? "第 " +
            (t.index + 1) +
            " 笔 · " +
            [t.left, t.right]
              .map((f) =>
                f
                  ? f[0] +
                    " " +
                    f[1] +
                    " " +
                    (f[2] === "buy" ? "买" : "卖") +
                    " " +
                    f[3] +
                    " 股"
                  : "无对应成交",
              )
              .join(" / ")
          : "保存的成交列表相同。"}
      </p>
    </div>
  );
}

function AccountCurves({ children: arms, startCash }) {
  const [curves, setCurves] = useState([]),
    [error, setError] = useState("");
  const keys = arms.map((a) => a.id).join(",");
  useEffect(() => {
    let live = true;
    Promise.all(
      arms.map(async (a) => ({
        role: a.role,
        curve: (await api("/daily-backtests/" + a.id + "/curve")).rows,
      })),
    )
      .then((v) => {
        if (live) setCurves(v);
      })
      .catch((e) => {
        if (live) setError(e.message);
      });
    return () => {
      live = false;
    };
  }, [keys]);
  if (error) return <p role="alert">{error}</p>;
  if (!curves.length) return <p role="status">读取已保存的每日净值…</p>;
  const dates = Array.from(
    new Set(curves.flatMap((a) => a.curve.map((r) => r.date))),
  ).sort();
  return (
    <Lines
      dates={dates}
      title="各独立模拟账户相对初始资金的收益"
      lines={curves.map((x) => {
        const byDate = new Map(
          x.curve.map((r) => [r.date, r.equity ?? r.nav ?? r.total_nav]),
        );
        return {
          name: roles[x.role],
          data: dates.map((d) =>
            byDate.get(d) == null
              ? null
              : (Number(byDate.get(d)) / Number(startCash) - 1) * 100,
          ),
        };
      })}
    />
  );
}
function SavedComparison({ id, row, items, compareId }) {
  const [other, setOther] = useState(compareId || ""),
    [report, setReport] = useState(null),
    [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    setReport(null);
    setError("");
    if (other)
      api(
        "/research-runs/" + id + "/compare?other=" + encodeURIComponent(other),
      )
        .then((v) => {
          if (live) setReport(v);
        })
        .catch((e) => {
          if (live) setError(e.message);
        });
    return () => {
      live = false;
    };
  }, [id, other]);
  useEffect(() => {
    setOther(compareId || "");
  }, [compareId]);
  const choices = items.filter(
    (x) => x.id !== id && x.type === row.type && x.status === "completed",
  );
  return (
    <section className="rr-section">
      <h2>与已保存的研究比较</h2>
      {choices.length ? (
        <label>
          选择同类型的已完成记录
          <select value={other} onChange={(e) => setOther(e.target.value)}>
            <option value="">选择另一项研究</option>
            {choices.map((x) => (
              <option key={x.id} value={x.id}>
                {x.name} · {x.start} 至 {x.end} · {x.id.slice(-6)}
              </option>
            ))}
          </select>
        </label>
      ) : (
        <p className="rr-note">完成第二项同类研究后，可在这里比较。</p>
      )}
      {error && <p role="alert">{error}</p>}
      {report && (
        <>
          <p>
            第一项「{report.left.name}」，第二项「{report.right.name}」。
            {report.differences.length
              ? "同时变化的条件：" + report.differences.join("、") + "。"
              : "日期、范围及登记的研究条件一致。"}
          </p>
          <Table
            headers={["研究", "资产版本", "已保存的结论"]}
            rows={report.assets.map((entry, i) => [
              i ? "第二项" : "第一项",
              Object.values(entry).map(labelVersion).join(" / "),
              report.conclusions?.[i] || "尚未登记",
            ])}
          />
          {report.arms?.map((v) => (
            <Difference key={v.role} caption={roles[v.role]} value={v} />
          ))}
          {report.factor_diagnostics && (
            <Table
              headers={["比较项", "平均排名相关", "可计算日"]}
              rows={report.factor_diagnostics.map((v, i) => [
                i ? "第二项" : "第一项",
                num(v.mean_rank_ic),
                v.valid_ic_dates,
              ])}
            />
          )}
          {report.observations && (
            <Table
              headers={["研究", "观察对象", "区间涨跌"]}
              rows={report.observations.flatMap((obs, i) =>
                obs.map((v) => [
                  i ? "第二项" : "第一项",
                  v.name,
                  pct(v.change),
                ]),
              )}
            />
          )}
        </>
      )}
    </section>
  );
}
export function ResearchResult({ id, onNavigate, compareId }) {
  const retryKey = useRef(crypto.randomUUID());
  const [record, setRecord] = useState(null),
    [error, setError] = useState(""),
    [items, setItems] = useState([]),
    [revision, setRevision] = useState(0);
  const [armIndex, setArmIndex] = useState(0),
    [pair, setPair] = useState(null),
    [note, setNote] = useState(""),
    [notice, setNotice] = useState(""),
    [working, setWorking] = useState(false);
  useEffect(() => {
    let live = true,
      timer;
    const read = async () => {
      try {
        const r = await api("/research-runs/" + id);
        if (!live) return;
        setRecord(r);
        setError("");
        if (active(r.status)) {
          timer = setTimeout(read, 1050);
          return;
        }
        const history = await api("/research-runs");
        if (live) setItems(history.runs);
        if (r.type === "combo" && r.status === "completed") {
          const compared = await api(
            "/research-runs/" + id + "/arms-comparison",
          );
          if (live) setPair(compared);
        }
      } catch (e) {
        if (live) setError(e.message);
      }
    };
    read();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [id, revision]);
  useEffect(() => {
    if (record?.id) setNote(record.conclusion || "");
  }, [record?.id, record?.conclusion]);
  const act = async (fn) => {
    setWorking(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(e.message);
    } finally {
      setWorking(false);
    }
  };
  if (!record)
    return (
      <div className="rr">
        <p role={error ? "alert" : "status"}>{error || "读取研究记录…"}</p>
        {error && (
          <button onClick={() => setRevision(revision + 1)}>重新读取</button>
        )}
      </div>
    );
  const { type, config, children: arms } = record;
  const arm = arms[armIndex] || arms[0];
  return (
    <div className="rr">
      <header>
        <span>
          {MODES[type]} · {state(record.status)}
        </span>
        <h1>{record.name}</h1>
        <ResearchReportDownload key={record.id} source="research" identity={record.id} title={record.name} status={record.status} />
        <p>
          {record.start} 至 {record.end} · 数据 {record.panel.name} ·{" "}
          {record.panel.dataset_identity}
        </p>
      </header>
      {error && (
        <p className="rr-alert" role="alert">
          {error}
        </p>
      )}
      {record.error && (
        <p className="rr-alert" role="alert">
          {record.error}
        </p>
      )}
      {notice && <p role="status">{notice}</p>}
      <section className="rr-section">
        <h2>本次研究依据</h2>
        <div className="rr-grid">
          {Object.entries(record.assets).map(([key, v]) => (
            <p key={key}>
              {
                {
                  factor: "因子",
                  strategy: "策略",
                  macro: "宏观时段",
                  combo: "组合",
                }[key]
              }
              <br />
              <b>{labelVersion(v)}</b>
            </p>
          ))}
        </div>
        {config.hypothesis && <p>假设　{config.hypothesis}</p>}
        <p className="rr-note">
          {type === "macro"
            ? "历史时段观察"
            : config.scope === "dataset"
              ? "本版本全部股票"
              : config.scope === "declared_full_shsz"
                ? "声明沪深全市场"
                : "指定股票 " + config.codes.join("、")}
          {config.cash
            ? " · 初始资金 " +
              num(config.cash) +
              " 元 · " +
              (config.profile === "historical" ? "历史费用" : "聚宽对照费用")
            : ""}
          {type === "combo" ? " · 宏观时段用于事后探索。" : ""}
        </p>
        <details>
          <summary>固定输入与版本编号</summary>
          <pre>
            {JSON.stringify(
              { 版本: record.assets, 参数: config, 数据: record.input_files },
              null,
              2,
            )}
          </pre>
        </details>
      </section>
      {record.panel.evidence_kind === "synthetic" && (
        <p className="rr-note">
          本次使用合成练习行情，结果用于核对操作、选股与模拟记账。
        </p>
      )}
      {record.period && (
        <section className="rr-section">
          <h2>宏观时段的依据</h2>
          <p>
            {record.period.start} 至 {record.period.end} · 历史回顾
          </p>
          <p>{record.period.rationale}</p>
          <p className="rr-note">
            原始资料 {record.period.source || "未登记"} · 发布时间{" "}
            {record.period.published_at || "未登记"}
            。手选时段没有当时已登记的放行证明。
          </p>
        </section>
      )}
      {record.observation && <Observation value={record.observation} />}
      {arms.length > 0 && (
        <section
          className="rr-section"
          aria-live={active(record.status) ? "polite" : "off"}
        >
          <h2>运行状态与结果</h2>
          <Table
            headers={[
              "研究组",
              "状态",
              "进度 / 反馈",
              ...(type === "factor"
                ? []
                : ["累计收益", "最大回撤", "交易费用（元）"]),
            ]}
            rows={arms.map((a) => [
              roles[a.role],
              state(a.status),
              a.status === "not_started"
                ? "等待前一组有效完成"
                : a.message ||
                  (a.progress
                    ? a.progress.sessions +
                      " / " +
                      a.progress.total_sessions +
                      " 个交易日"
                    : a.phase || "等待计算"),
              ...(type === "factor"
                ? []
                : [
                    pct(a.metrics?.total_return),
                    pct(a.metrics?.max_drawdown),
                    num(a.metrics?.total_transaction_fees),
                  ]),
            ])}
          />
          {active(record.status) && (
            <button
              className="button secondary"
              disabled={working}
              onClick={() =>
                act(async () => {
                  await api("/research-runs/" + id + "/cancel", {});
                  setNotice("已提交停止请求。");
                })
              }
            >
              停止本次研究
            </button>
          )}
          {record.status === "completed" && type !== "factor" && (
            <AccountCurves startCash={config.cash}>{arms}</AccountCurves>
          )}
          {arms.length > 1 && (
            <label>
              查看哪组逐股证据
              <select
                value={armIndex}
                onChange={(e) => setArmIndex(Number(e.target.value))}
              >
                {arms.map((v, i) => (
                  <option key={v.role} value={i}>
                    {roles[v.role]}
                  </option>
                ))}
              </select>
            </label>
          )}
          {arm?.quality && !arm.quality.passed && (
            <div className="rr-alert">
              <b>数据检查未通过</b>
              <p>
                {arm.quality.blocking_units}{" "}
                项阻断。请补齐来源后使用核验通过的数据版本重新运行。
              </p>
              <details open>
                <summary>缺项、范围与原因</summary>
                <pre>{JSON.stringify(arm.quality.findings, null, 2)}</pre>
              </details>
              <button
                className="button secondary"
                onClick={() => onNavigate("data")}
              >
                查看数据与任务
              </button>
            </div>
          )}
          {arm?.error_detail && (
            <details>
              <summary>技术失败原因</summary>
              <pre>{arm.error_detail}</pre>
            </details>
          )}
          {arm?.status === "completed" && type !== "factor" && (
            <DailyRunDetails
              key={arm.id}
              run={arm}
              calendar={record.calendar || []}
              onError={setError}
            />
          )}
          {arm?.downloads?.length > 0 && (
            <details>
              <summary>导出本组完整结果与原始证据</summary>
              <div className="rr-row">
                {arm.downloads.map((f) => (
                  <a
                    key={f}
                    href={"/api/v1/daily-backtests/" + arm.id + "/files/" + f}
                    download
                  >
                    {f === "results.zip" ? "完整压缩包" : f}
                  </a>
                ))}
              </div>
            </details>
          )}
        </section>
      )}
      {record.can_resume && (
        <div className="rr-row">
          <button
            className="button primary"
            disabled={working}
            onClick={() =>
              act(async () => {
                await api("/research-runs/" + id + "/resume", {});
                setRevision((n) => n + 1);
                setNotice("已按原数据与版本继续，保留已完成部分。");
              })
            }
          >
            从保存点继续本次研究
          </button>
        </div>
      )}
      {arm?.factor_result && <FactorDetails record={record} child={arm} />}
      {pair && (
        <>
          <Difference caption="加入因子后，有什么变化？" value={pair.factor} />
          <Difference
            caption="加入宏观时段后，有什么变化？"
            value={pair.macro}
          />
        </>
      )}
      {record.status === "completed" && (
        <SavedComparison
          id={id}
          row={record}
          items={items}
          compareId={compareId}
        />
      )}
      {!active(record.status) && (
        <section className="rr-section">
          <h2>研究结论</h2>
          <label>
            记录结果、适用范围与反例
            <textarea
              rows="3"
              value={note}
              onChange={(e) => {
                setNote(e.target.value);
                setNotice("");
              }}
            />
          </label>
          <div className="rr-row">
            <button
              className="button primary"
              disabled={working || !note.trim()}
              onClick={() =>
                act(async () => {
                  const v = await api("/research-runs/" + id + "/conclusion", {
                    text: note,
                  });
                  setNote(v.text);
                  setNotice("研究结论已保存。");
                })
              }
            >
              保存结论
            </button>
            <button
              className="button secondary"
              disabled={working}
              onClick={() =>
                act(async () => {
                  const v = await api("/research-runs/" + id + "/retry", {
                    submission_key: retryKey.current,
                  });
                  onNavigate("runs", { type, record: v.id });
                })
              }
            >
              按原版本与参数重新运行
            </button>
            <button
              className="button text"
              onClick={() => onNavigate("runs", { type, id: record.asset_id })}
            >
              以此版本开始另一项研究
            </button>
          </div>
        </section>
      )}
    </div>
  );
}
