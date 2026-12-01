import { ResearchReportDownload } from "./ResearchReportDownload.jsx";
import React, { useEffect, useState } from "react";
import { ResearchPractice } from "./ResearchPractice.jsx";
import { openRecord } from "./workbenchRoutes.js";
import { Pending, useRead } from "./WorkbenchRead.jsx";
import { formatTime, formatValue, statusLabels } from "./contracts.js";

const types = {
  factor: "因子",
  strategy: "策略",
  "macro-period": "宏观时段",
  combo: "回测组合",
  run: "运行配置",
  "macro-research": "宏观研究",
};
const sources = {
  research: "版本研究",
  daily: "日线研究",
  v04: "研究报告",
  snapshot: "快照研究",
  archive: "命令行存档",
};
export function TaskLinks({ links, onNavigate, label = "相关工具" }) {
  return (
    <details className="wk-expert">
      <summary>{label}</summary>
      <div className="wk-links">
        {links.map(([name, page, params]) => (
          <button
            key={name}
            type="button"
            onClick={() => onNavigate(page, params)}
          >
            {name}
          </button>
        ))}
      </div>
    </details>
  );
}
function briefVersion(value) {
  return value == null
    ? "未标版本"
    : String(value).length > 12
      ? String(value).slice(0, 10)
      : value;
}
function Row({ name, sub, action, onClick }) {
  return (
    <div className="wk-line">
      <div>
        <b>{name}</b>
        {sub && <small>{sub}</small>}
      </div>
      <button type="button" className="table-link" onClick={onClick}>
        {action}
      </button>
    </div>
  );
}
function Sheet({ title, children, extra }) {
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>{title}</h2>
        {extra}
      </div>
      {children}
    </section>
  );
}
export function Coverage({ info, onNavigate }) {
  if (!info.value) return <Pending result={info} />;
  const x = info.value;
  return (
    <div className="wk-cover">
      <div>
        <strong>
          {x.ready
            ? x.securities.toLocaleString() +
              " 只证券 · " +
              x.sessions.toLocaleString() +
              " 个交易日"
            : "尚未准备本机日线行情"}
        </strong>
        <p>
          {x.ready
            ? x.start +
              " 至 " +
              x.end +
              "。因子研究可选此范围，策略运行还会检查成员资格、交易与来源。"
            : "可以先编写并保存因子、策略和宏观时段。运行需要准备对应资料。"}
        </p>
      </div>
      <button type="button" onClick={() => onNavigate("data")}>
        检查数据覆盖
      </button>
    </div>
  );
}
export function ResearchHome({ state, onNavigate }) {
  const info = useRead("/workbench/overview"),
    library = useRead("/research-assets"),
    history = useRead("/workbench/history?limit=3");
  const recent = library.value
    ? [
        ...library.value.drafts.map((x) => ({ ...x, draft: true })),
        ...library.value.versions,
      ]
        .sort((a, b) =>
          (b.updated_at || b.created_at || "").localeCompare(
            a.updated_at || a.created_at || "",
          ),
        )
        .slice(0, 4)
    : [];
  const held = info.value?.held || [],
    pending = state.tasks.filter((t) =>
      ["queued", "running"].includes(t.status),
    );
  const resume = (x) => {
    if (x.asset_type === "macro-study" || x.asset_type === "macro-research")
      return onNavigate("v04", { tab: "macro", draft: x.id });
    if (x.asset_type === "run")
      return onNavigate("runs", {
        type: x.run_type || "strategy",
        draft: x.id,
      });
    onNavigate("assets", {
      type: x.asset_type,
      action: x.draft ? "draft" : "open",
      id: x.id,
    });
  };
  return (
    <div className="wk-stack">
      <header className="wk-heading">
        <small>个人研究</small>
        <h1>研究首页</h1>
        <p>从一个研究想法开始，或接着上次的版本继续。</p>
      </header>
      <Coverage info={info} onNavigate={onNavigate} />
      <Sheet title="每日策略选股">
        <Row name="查看一个交易日的入选股票" sub="选择策略版本和交易日，对照入选依据、日周 K 线和个人指标。"
          action="打开选股看盘" onClick={() => onNavigate("picks")} />
      </Sheet>
      <Sheet title="开始研究">
        <div className="wk-start">
          {[
            ["新建因子", "定义可重复使用的选股指标", "factor"],
            ["新建策略", "编写选股、仓位和退出规则", "strategy"],
            ["新建宏观研究", "整理发布证据，留下判断与反证", "macro"],
            ["发起回测", "选择已保存的版本，检验研究想法", "run"],
          ].map(([name, sub, type]) => (
            <button
              type="button"
              key={type}
              aria-label={name}
              aria-description={sub}
              onClick={() =>
                type === "macro"
                  ? onNavigate("v04", { tab: "macro" })
                  : type === "run"
                    ? onNavigate("runs")
                    : onNavigate("assets", { type, action: "new" })
              }
            >
              <span>
                <b>{name}</b>
                <small>{sub}</small>
              </span>
              <span aria-hidden="true">›</span>
            </button>
          ))}
        </div>
      </Sheet>
      <div className="wk-columns">
        <Sheet
          title="继续上次工作"
          extra={
            <button className="table-link" onClick={() => onNavigate("assets")}>
              我的研究
            </button>
          }
        >
          {!library.value ? (
            <Pending result={library} />
          ) : recent.length ? (
            recent.map((x) => (
              <Row
                key={x.id}
                name={x.name}
                sub={
                  (types[x.asset_type] || "研究") +
                  " · " +
                  (x.draft ? "草稿" : "版本 " + briefVersion(x.version)) +
                  " · " +
                  formatTime(x.updated_at || x.created_at)
                }
                action={x.draft ? "继续编辑" : "查看版本"}
                onClick={() => resume(x)}
              />
            ))
          ) : (
            <p className="muted">保存的草稿和版本会出现在这里。</p>
          )}
        </Sheet>
        <Sheet title="今日事项">
          <Row
            name={
              pending.length
                ? pending.length + " 项任务待处理或运行中"
                : "当前没有排队任务"
            }
            sub={
              pending.some((t) => held.includes(t.id))
                ? "旧任务等待你选择是否继续。"
                : "在数据与任务查看进度和失败原因。"
            }
            action="查看任务"
            onClick={() => onNavigate("data")}
          />
          <Row
            name="每日计划与模拟账户"
            sub="按账户查看生效版本、持仓和当日计划。"
            action="查看当日运行"
            onClick={() => onNavigate("accounts")}
          />
        </Sheet>
      </div>
      <ResearchPractice compact onNavigate={onNavigate} />
      <Sheet
        title="最近研究记录"
        extra={
          <button className="table-link" onClick={() => onNavigate("history")}>
            查看全部
          </button>
        }
      >
        {!history.value ? (
          <Pending result={history} />
        ) : history.value.items.length ? (
          history.value.items.map((x) => (
            <Row
              key={x.source + x.id}
              name={x.title}
              sub={sources[x.source] + " · " + formatTime(x.created_at)}
              action="查看记录"
              onClick={() => openRecord(x, onNavigate)}
            />
          ))
        ) : (
          <p>运行完成后，可从这里找回结果和结论。</p>
        )}
      </Sheet>
    </div>
  );
}
export function TaskQueue({ state, post, busy, viewTask, onNavigate }) {
  const info = useRead("/workbench/overview");
  const [released, setReleased] = useState([]);
  const held = (info.value?.held || []).filter((id) => !released.includes(id));
  return (
    <Sheet
      title="后台研究任务"
      extra={
        <span className="wk-badge">
          {state.worker?.status === "running"
            ? "计算进程已启动"
            : state.worker?.status === "stopped"
              ? "计算进程已停止"
              : "正在核对进程"}
        </span>
      }
    >
      {state.worker?.status === "stopped" && (
        <button
          className="button secondary"
          onClick={() => post("/worker/restart", {}, "已请求恢复研究进程。")}
        >
          恢复研究进程
        </button>
      )}
      {!state.tasks.length && <p className="muted">当前没有后台任务。</p>}
      {state.tasks.map((t) => (
        <div className="wk-line" key={t.id}>
          <div>
            <b>
              {{
                v04_research: "历史研究",
                sample: "验证行情样本",
                collect: "采集原始行情",
                tushare_pull: "Tushare 拉取",
                backtest: "快照回测",
                demo: "初始化练习资料",
              }[t.kind] || kindNames(t.kind)}
            </b>
            <small>
              {formatTime(t.created_at)} ·{" "}
              {held.includes(t.id) && t.status === "queued"
                ? "旧任务待确认"
                : statusLabels[t.status] || t.status}
              　{t.message}
            </small>
          </div>
          <div className="wk-links">
            {held.includes(t.id) && t.status === "queued" && (
              <button
                disabled={busy}
                onClick={async () => {
                  if (
                    await post(
                      "/tasks/" + encodeURIComponent(t.id) + "/release",
                      {},
                      "已允许后台执行这项旧任务。",
                    )
                  )
                    setReleased((v) => [...v, t.id]);
                }}
              >
                允许执行此任务
              </button>
            )}
            <button onClick={() => viewTask(t.id)}>查看详情</button>
          </div>
        </div>
      ))}
    </Sheet>
  );
}
function kindNames(kind) {
  return (
    {
      rolling: "滚动研究",
      daily: "定期研究",
      v04_daily: "生成每日计划",
      v04_execute: "执行模拟计划",
      research: "因子研究",
      probe: "检测数据权限",
      v04_update: "更新数据",
      data_sample: "验证行情样本",
      data_collect: "采集原始行情",
    }[kind] || kind
  );
}
export function DataOverview({ state, onNavigate, children, ...actions }) {
  const info = useRead("/workbench/overview");
  return (
    <div className="wk-stack">
      <header className="wk-heading">
        <small>工作区</small>
        <h1>数据与任务</h1>
      </header>
      <Sheet title="数据覆盖">
        {info.value ? (
          <>
            <p>
              {info.value.ready
                ? `日线行情覆盖 ${info.value.securities} 只证券，${info.value.start} 至 ${info.value.end}。`
                : "尚未找到可用日线行情。"}
            </p>
            <p className="muted">
              快照研究另有 {state.snapshots.length}{" "}
              个已登记快照。每次运行按所选用途检查资料。
            </p>
          </>
        ) : (
          <Pending result={info} />
        )}
        <div className="wk-links">
          <button onClick={() => onNavigate("sources", {section:"use"})}>
            管理数据版本与补资料
          </button>
          <button onClick={() => onNavigate("sources", {section:"collect"})}>补充真实行情</button>
          <button onClick={() => onNavigate("sources", {section:"repair"})}>处理回测缺口</button>
          <button onClick={() => onNavigate("settings", {section:"exports"})}>导出数据与研究结果</button>
        </div>
      </Sheet>
      <ResearchPractice onNavigate={onNavigate} />
      {children}
      <TaskQueue state={state} {...actions} onNavigate={onNavigate} />
    </div>
  );
}
export function ResearchHistory({ route, onNavigate }) {
  const q = route.q || "",
    source = route.source || "",
    page = Math.max(0, Number(route.offset) || 0);
  const [text, setText] = useState(q),
    [picks, setPicks] = useState([]);
  useEffect(() => {
    setText(q);
  }, [q]);
  const query = (changes) => onNavigate("history", { q, source, ...changes });
  const result = useRead(
    "/workbench/history?" +
      new URLSearchParams({ q, source, offset: page, limit: 20 }),
  );
  const chosen = (x) =>
    picks.some((y) => y.id === x.id && y.source === x.source);
  return (
    <section className="wk-stack">
      <header className="wk-heading">
        <small>运行与结果</small>
        <h1>研究记录</h1>
      </header>
      <Sheet title="查找历史研究">
        <form
          className="wk-filters"
          onSubmit={(e) => {
            e.preventDefault();
            query({ q: text.trim(), offset: 0 });
          }}
        >
          <label>
            名称、问题或结论
            <input value={text} onChange={(e) => setText(e.target.value)} />
          </label>
          <label>
            记录来源
            <select
              value={source}
              onChange={(e) =>
                query({ source: e.target.value, q: text.trim(), offset: 0 })
              }
            >
              <option value="">全部来源</option>
              {Object.entries(sources).map(([k, n]) => (
                <option key={k} value={k}>
                  {n}
                </option>
              ))}
            </select>
          </label>
          <button type="submit" className="button secondary">
            查找
          </button>
        </form>
        {!result.value ? (
          <Pending result={result} />
        ) : (
          <>
            <p className="muted">
              共 {result.value.total} 条。可勾选两条记录对照。
            </p>
            {result.value.items.map((x) => (
              <div className="wk-line" key={x.source + x.id}>
                <label className="wk-pick">
                  <input
                    type="checkbox"
                    checked={chosen(x)}
                    disabled={!chosen(x) && picks.length === 2}
                    onChange={(e) =>
                      setPicks((prev) =>
                        e.target.checked
                          ? [...prev, x]
                          : prev.filter(
                              (y) => y.id !== x.id || y.source !== x.source,
                            ),
                      )
                    }
                  />
                  <span>
                    <b>{x.title}</b>
                    <small>
                      {sources[x.source]} · {statusLabels[x.status] || x.status}{" "}
                      · {x.start || x.created_at?.slice(0, 10)}{" "}
                      {x.end ? "至 " + x.end : ""}
                    </small>
                  </span>
                </label>
                <button
                  className="table-link"
                  onClick={() => openRecord(x, onNavigate)}
                >
                  查看记录
                </button>
              </div>
            ))}
            {!result.value.total && (
              <p>没有匹配的研究，请调整关键词或开始一次运行。</p>
            )}
            <div className="wk-links">
              {page > 0 && (
                <button
                  onClick={() => query({ offset: Math.max(0, page - 20) })}
                >
                  上一页
                </button>
              )}
              {page + 20 < result.value.total && (
                <button onClick={() => query({ offset: page + 20 })}>
                  下一页
                </button>
              )}
            </div>
          </>
        )}
      </Sheet>
      {picks.length === 2 && (
        <Sheet title="对照所选记录">
          <div className="wk-columns">
            {picks.map((x) => (
              <div key={x.source + x.id}>
                <h3>{x.title}</h3>
                <p>
                  {sources[x.source]} · {x.start || "未登记起日"} 至{" "}
                  {x.end || "未登记止日"}
                </p>
                <p>{x.note || x.question || "原记录内可查看输入与结果。"}</p>
                <button onClick={() => openRecord(x, onNavigate)}>
                  打开原记录
                </button>
              </div>
            ))}
          </div>
          {picks.every((x) => x.source === "daily") ? (
            <button
              onClick={() => openRecord(picks[0], onNavigate, picks[1].id)}
            >
              比较运行条件和账本
            </button>
          ) : picks.every((x) => x.source === "research") ? (
            <button
              onClick={() => openRecord(picks[0], onNavigate, picks[1].id)}
            >
              比较研究结果
            </button>
          ) : (
            <p className="muted">
              请核对数据、区间、费用及执行口径后解释收益差异。
            </p>
          )}
        </Sheet>
      )}
    </section>
  );
}
export function Archive({ id }) {
  const path =
    "/workbench/archives/" +
    (id || "").split("/").map(encodeURIComponent).join("/");
  const result = useRead(path);
  if (!result.value) return <Pending result={result} />;
  const { name, summary, files, metrics } = result.value;
  return (
    <div className="wk-stack">
      <header className="wk-heading">
        <small>历史命令行存档 · 只读</small>
        <h1>{name}</h1>
        <ResearchReportDownload key={id} source="archive" identity={id} title={name} status={summary.run_complete?"completed":"incomplete"} />
        <p>
          {summary.start && summary.end
            ? `${summary.start} 至 ${summary.end} · ${summary.sessions ?? "—"} 个交易日 · ${summary.fills ?? "—"} 笔成交`
            : "存档摘要尚不完整，可下载已写入的原件。"}
        </p>
      </header>
      <Sheet title="原始研究输出">
        <dl className="wk-facts">
          {[
            ["期初资金（元）", "initial", "money"],
            ["期末资产（元）", "final", "money"],
            ["区间收益", "total_return", "pct"],
            ["最大回撤", "max_drawdown", "pct"],
          ].map(([label, key, format]) => (
            <div key={key}>
              <dt>{label}</dt>
              <dd>{formatValue(metrics[key], format)}</dd>
            </div>
          ))}
        </dl>
        <p>{summary.run_complete ? "已完成全区间" : "运行未完整结束"}</p>
        <details>
          <summary>绩效指标与原始精度</summary>
          <pre>{JSON.stringify(metrics, null, 2)}</pre>
        </details>
        {files.map((name) => (
          <div key={name} className="wk-line">
            <span>{name}</span>
            <a
              href={"/api/v1" + path + "/files/" + encodeURIComponent(name)}
              download
            >
              下载原件
            </a>
          </div>
        ))}
      </Sheet>
    </div>
  );
}
