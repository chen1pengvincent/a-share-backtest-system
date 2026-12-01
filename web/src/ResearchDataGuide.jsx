import React, { useState } from "react";
import { useRead } from "./WorkbenchRead.jsx";
import { openRecord } from "./workbenchRoutes.js";
import { ResearchPractice } from "./ResearchPractice.jsx";
import "./ResearchDataGuide.css";

const sections = {
  use: "选择研究行情",
  collect: "补充真实行情",
  repair: "处理回测缺口",
  expert: "快照与专业工具",
};
const studies = {
  factor: ["研究一个因子", "因子分组需要可计算的历史窗口和之后的收益观察期。"],
  strategy: [
    "回测一条策略",
    "运行前会逐项检查持仓范围、股票历史资格、交易规则和公司行动。",
  ],
  macro: [
    "观察宏观时段",
    "选用覆盖观察起止日的版本，可以把已收录的股票和指数放在一起比较。",
  ],
  combo: [
    "比较策略、因子和宏观时段",
    "三个组合分组共用同一版本的行情，并分别保留模拟订单和账本。",
  ],
};

function ReadState({ error, retry }) {
  return error ? (
    <p className="message error" role="alert">
      {error}{" "}
      <button type="button" onClick={retry}>
        重新读取
      </button>
    </p>
  ) : (
    <p role="status">正在读取本机资料…</p>
  );
}

function AvailablePanels({ go, choose, refresh }) {
  const [selected, setSelected] = useState(""),
    [study, setStudy] = useState("factor"),
    [query, setQuery] = useState("");
  const [attempt, setAttempt] = useState(0);
  const read = useRead(
    "/research-runs/options" +
      (selected ? "?dataset=" + encodeURIComponent(selected) : ""),
    refresh + ":" + attempt,
  );
  const data = read.value,
    panels = data?.datasets || [];
  const panel = panels.find((item) => item.id === data?.dataset_id);
  const filter = query.trim().toLowerCase();
  const matches = (data?.securities || []).filter((stock) =>
    [stock.code, stock.name, ...(stock.aliases || [])]
      .join(" ")
      .toLowerCase()
      .includes(filter),
  );
  return (
    <section className="panel guide-section" aria-label="选择研究行情">
      <h2>选择研究行情</h2>
      {!data ? (
        <ReadState error={read.error} retry={() => setAttempt((n) => n + 1)} />
      ) : !panels.length ? (
        <>
          <p>
            当前工作区还没有可选日线行情。可以先保存因子或策略，再准备研究数据。
          </p>
          <div className="wk-links">
            <button type="button" onClick={() => choose("collect")}>
              准备行情或练习数据
            </button>
            <button
              type="button"
              onClick={() => go("assets", { type: "factor", action: "new" })}
            >
              先编写因子
            </button>
            <button
              type="button"
              onClick={() => go("assets", { type: "strategy", action: "new" })}
            >
              先编写策略
            </button>
          </div>
        </>
      ) : (
        <>
          <div className="guide-fields">
            <label>
              研究目的
              <select
                aria-label="研究目的"
                value={study}
                onChange={(e) => setStudy(e.target.value)}
              >
                {Object.entries(studies).map(([id, [name]]) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              可选行情版本（{panels.length}）
              <select
                aria-label="可选行情版本"
                value={data.dataset_id || ""}
                onChange={(e) => {
                  setSelected(e.target.value);
                  setQuery("");
                }}
              >
                {!panel && (
                  <option value="">原版本当前不可用，请重新选择</option>
                )}
                {panels.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name} · {item.securities} 只 · {item.start} 至{" "}
                    {item.end}
                    {item.id.startsWith("pull-")
                      ? " · " + item.id.slice(-6)
                      : ""}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {panel && (
            <>
              <div className="guide-coverage">
                <span>
                  {panel.evidence_kind === "synthetic"
                    ? "合成练习"
                    : "本机日线行情"}
                </span>
                <b>{panel.securities} 只证券</b>
                <span>{data.calendar.length} 个交易日</span>
                <span>
                  {panel.start} 至 {panel.end}
                </span>
              </div>
              <details className="guide-details">
                <summary>核对股票和指数覆盖</summary>
                <p>
                  已登记指数 ·{" "}
                  {data.indices.length
                    ? data.indices
                        .map((x) =>
                          x.code === "CSI_ALL" &&
                          x.provider_code === "000985.CSI"
                            ? "中证全指"
                            : x.name,
                        )
                        .join("、")
                    : "本版本未登记指数"}
                </p>
                <label>
                  查找股票名称或代码
                  <input
                    type="search"
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    placeholder="输入证券名称或代码"
                  />
                </label>
                <p aria-live="polite">
                  {matches.length
                    ? matches
                        .slice(0, 8)
                        .map(
                          (x) =>
                            (x.name || x.code) + (x.name ? " " + x.code : ""),
                        )
                        .join("、")
                    : "这个版本里没有匹配的证券。"}
                  {matches.length > 8 && " 等 " + matches.length + " 只"}
                </p>
                <small>数据版本标识 · {panel.dataset_identity}</small>
              </details>
              <p>{studies[study][1]} 下一步选择已保存的研究版本和区间。</p>
              <button
                type="button"
                className="button primary"
                onClick={() => go("runs", { type: study, dataset: panel.id })}
              >
                使用此行情{studies[study][0]}
              </button>
            </>
          )}
        </>
      )}
    </section>
  );
}

function Repair({ active, go, choose }) {
  const [attempt, setAttempt] = useState(0);
  const read = useRead(active ? "/workbench/history?limit=20" : null, attempt);
  const records = (read.value?.items || []).filter((x) =>
    ["failed", "blocked", "interrupted"].includes(x.status),
  );
  return (
    <section className="panel guide-section">
      <h2>定位一次回测的缺口</h2>
      <p>
        打开受阻的运行，在预检里找到受影响的股票、日期和字段，再决定补哪类资料。
      </p>
      {!read.value ? (
        <ReadState error={read.error} retry={() => setAttempt((n) => n + 1)} />
      ) : records.length ? (
        <ul className="guide-blocked">
          {records.map((x) => (
            <li key={x.source + x.id}>
              <span>
                <b>{x.title}</b>
                <small>
                  {x.start || x.created_at?.slice(0, 10)}
                  {x.end ? " 至 " + x.end : ""}
                </small>
              </span>
              <button type="button" onClick={() => openRecord(x, go)}>
                查看运行详情
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">
          最近 20 条研究记录中没有受阻、中断或失败的运行。
        </p>
      )}
      <button type="button" onClick={() => go("history")}>
        查找其他运行记录
      </button>
      <h3>按预检提示处理</h3>
      <div className="guide-next">
        <div>
          <b>行情日期、复权或交易日数据缺失</b>
          <p>
            先核对所选行情的日期和股票范围；需要额外日期或字段时，再发起拉取。
          </p>
        </div>
        <button type="button" onClick={() => choose("collect")}>
          补充行情
        </button>
      </div>
      <div className="guide-next">
        <div>
          <b>来源索引、历史入选资格或公司行动缺少依据</b>
          <p>
            按预检列出的证券与生效日，找回上市、退市、转板或公司行动原件。保留原件、取得时间与文件摘要，把来源引用登记到对应证券和日期。
          </p>
        </div>
      </div>
      <details className="guide-details">
        <summary>日线回测如何使用补证后的版本</summary>
        <p>
          已有带资格证据的标准化 SQLite
          资料时，可在仓库目录导出独立的行情版本。下列路径需换成实际路径，输出使用新的空目录。
        </p>
        <pre>{`./.venv/bin/python scripts/export_compact_dataset.py --dataset "/原件工作区/资料.sqlite" --out "/独立目录/新行情版本"`}</pre>
        <p>
          结束原工作区的本地服务，再绑定新版本。打开“运行与结果”，使用原策略、股票和区间发起一次新运行并检查预检结果。
        </p>
        <pre>{`./.venv/bin/ashare web --work local-data --data "/独立目录/新行情版本" --workspace "/原工作区"`}</pre>
      </details>
    </section>
  );
}

export function ResearchDataGuide({
  state,
  section,
  onNavigate: go,
  children,
}) {
  const selected = Object.hasOwn(sections, section) ? section : "use";
  const choose = (id) => go("sources", { section: id });
  const [refresh, setRefresh] = useState(0);
  return (
    <div className="wk-stack guide">
      <header className="wk-heading guide-heading">
        <div>
          <small>数据与任务</small>
          <h1>管理研究数据</h1>
        </div>
        <button type="button" onClick={() => go("data")}>
          返回数据与任务
        </button>
      </header>
      <nav className="guide-modes" aria-label="数据管理目的">
        {Object.entries(sections).map(([id, title]) => (
          <button
            type="button"
            key={id}
            aria-current={selected === id ? "page" : undefined}
            onClick={() => choose(id)}
          >
            {title}
          </button>
        ))}
      </nav>
      <div hidden={selected !== "use"}>
        <AvailablePanels go={go} choose={choose} refresh={refresh} />
      </div>
      <div hidden={selected !== "collect"} className="guide-stack">
        <section className="panel guide-section">
          <h2>补充真实行情</h2>
          {state.workspace?.historical_data_mode ? (
            <>
              <p>
                这个工作区已启用历史资料模式。按已登记的历史版本、来源和限额更新，完成后核对覆盖。
              </p>
              <button
                type="button"
                onClick={() => go("v04", { tab: "research", section: "data" })}
              >
                查看历史资料与更新
              </button>
            </>
          ) : (
            <>
              <p>
                需要额外日期、行情字段或指数时，到 Tushare
                选择日期和数据类别。股票沿用当前行情的名单；没有已绑定行情时使用内置
                30 股样本。提交拉取前可查看范围和接口权限。
              </p>
              <p className="muted">
                全部数据类别拉取并核验通过后，会增加独立行情版本。选择部分类别会保存原件和进度，此时可在拉取记录中查看。
              </p>
              <button
                type="button"
                className="button primary"
                onClick={() => go("settings", { section: "tushare" })}
              >
                配置或拉取 Tushare 数据
              </button>
            </>
          )}
          <div className="guide-next">
            <div>
              <b>已有包含来源与历史范围的研究 JSON</b>
              <p>
                导入 JSON
                或粘贴完整数据对象，核对来源、历史成员与日历，再登记为历史研究资料。
              </p>
            </div>
            <button
              type="button"
              onClick={() => go("v04", { tab: "research", section: "data" })}
            >
              登记已有研究资料
            </button>
          </div>
        </section>
        <ResearchPractice
          onNavigate={go}
          onReady={() => setRefresh((n) => n + 1)}
        />
      </div>
      <div hidden={selected !== "repair"}>
        <Repair active={selected === "repair"} go={go} choose={choose} />
      </div>
      <div hidden={selected !== "expert"} className="guide-stack">
        <section className="panel guide-section">
          <h2>快照与专业工具</h2>
          <p>
            历史快照研究按已保存的原件和版本复核。当前有{" "}
            {state.snapshots.length} 个数据快照、
            {state.data_collections?.length || 0} 个原始采集记录、
            {state.evidence_packs?.length || 0} 个来源证据包。
          </p>
          <button
            type="button"
            onClick={() => go("settings", { section: "exports" })}
          >
            导出数据与研究结果
          </button>
        </section>
        {children}
      </div>
    </div>
  );
}
