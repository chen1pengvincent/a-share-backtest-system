import React, { useEffect, useState } from "react";
import { ResearchReportDownload } from "./ResearchReportDownload.jsx";
import { downloadBlob } from "./api.js";
import { formatTime, isActive, statusLabels } from "./contracts.js";
import { openRecord } from "./workbenchRoutes.js";
import { Pending, useRead } from "./WorkbenchRead.jsx";
import { WorkspaceBackup } from "./WorkspaceBackup.jsx";
import "./WorkspaceExports.css";

const modes = [
  ["research", "完整研究报告", "导出因子代码、模拟交割单、账本和个股明细。"],
  ["market", "行情表", "按证券和日期下载 CSV，供 Excel 分析。"],
  ["backup", "工作区备份与恢复", "为换机或恢复保存研究资料和版本。"],
];

export function WorkspaceExports({ route, setPage }) {
  const mode = modes.some(([key]) => key === route.mode)
    ? route.mode
    : "research";
  const chooseMode = (mode) =>
    setPage("settings", { section: "exports", mode });
  return (
    <div className="wk-stack">
      <div>
        <button className="table-link" onClick={() => setPage("settings")}>
          返回设置
        </button>
      </div>
      <header className="wk-heading">
        <h1>导出数据与研究结果</h1>
      </header>
      <div className="ex-layout">
        <div className="ex-choices" role="group" aria-label="选择导出用途">
          {modes.map(([key, title, help]) => (
            <button
              key={key}
              type="button"
              aria-pressed={mode === key}
              onClick={() => chooseMode(key)}
            >
              <strong>{title}</strong>
              <small>{help}</small>
            </button>
          ))}
        </div>
        <div className="panel ex-sheet">
          {mode === "market" && <MarketExport setPage={setPage} />}
          {mode === "research" && (
            <ResearchExport setPage={setPage} route={route} />
          )}
          {mode === "backup" && <WorkspaceBackup />}
        </div>
      </div>
    </div>
  );
}

function MarketExport({ setPage }) {
  const [dataset, select] = useState("");
  const info = useRead(
    "/research-runs/options" +
      (dataset ? "?dataset=" + encodeURIComponent(dataset) : ""),
  );
  return (
    <>
      <h2>下载行情表</h2>
      <p>选择一个本机数据版本，以及一只股票或一个指数。</p>
      {!info.value ? (
        <Pending result={info} />
      ) : !info.value.datasets.length ? (
        <>
          <p>本机还没有可导出的日线行情。</p>
          <button
            className="button secondary"
            onClick={() => setPage("settings", { section: "tushare" })}
          >
            去拉取行情
          </button>
        </>
      ) : (
        <>
          <label>
            行情版本
            <select
              value={info.value.dataset_id || ""}
              onChange={(e) => select(e.target.value)}
            >
              {info.value.datasets.map((v) => (
                <option key={v.id} value={v.id}>
                  {v.name} · {v.securities} 只股票 · {v.start} 至 {v.end}
                </option>
              ))}
            </select>
          </label>
          <MarketFile key={info.value.dataset_id} options={info.value} />
        </>
      )}
    </>
  );
}

function MarketFile({ options }) {
  const { calendar, securities, indices, dataset_id: dataset } = options;
  const [kind, setKind] = useState(securities.length ? "stock" : "index");
  const [code, setCode] = useState("");
  const [filter, setFilter] = useState("");
  const [start, setStart] = useState(calendar.at(-20) || calendar[0] || "");
  const [end, setEnd] = useState(calendar.at(-1) || "");
  const [busy, setBusy] = useState(false),
    [message, setMessage] = useState(""),
    [error, setError] = useState("");
  const universe = kind === "stock" ? securities : indices;
  const query = filter.trim().toLowerCase();
  const choices = query
    ? universe.filter((i) =>
        (i.name + " " + i.code).toLowerCase().includes(query),
      )
    : universe;
  const instrument = choices.find((i) => i.code === code) || choices[0];
  const dates = calendar.filter((d) => d >= start && d <= end);
  const valid =
    instrument &&
    dates.length &&
    start >= calendar[0] &&
    end <= calendar.at(-1) &&
    end >= start;
  async function download(event) {
    event.preventDefault();
    if (!valid || busy) return;
    setBusy(true);
    setMessage("");
    setError("");
    try {
      const params = new URLSearchParams({
        dataset,
        kind,
        code: instrument.code,
        start: dates[0],
        end: dates.at(-1),
      });
      const response = await fetch("/api/v1/workbench/market-csv?" + params, {
        credentials: "same-origin",
        cache: "no-store",
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(body.error?.message || "行情表读取失败，请重试。");
      }
      const filename =
        instrument.code + "_" + dates[0] + "_" + dates.at(-1) + ".csv";
      downloadBlob(filename, await response.blob());
      setMessage(
        "已将 " +
          filename +
          " 交给浏览器下载，共 " +
          (response.headers.get("X-Row-Count") || dates.length) +
          " 个交易日。",
      );
    } catch (e) {
      setError(
        e instanceof TypeError
          ? "本地服务连接中断。重新连接后可再次下载这份行情。"
          : e.message,
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <form
      className="ex-form"
      onSubmit={download}
      onChange={() => {
        setMessage("");
        setError("");
      }}
    >
      <fieldset disabled={busy}>
        {universe.length > 40 && (
          <label>
            查找证券名称或代码
            <input
              type="search"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
            />
          </label>
        )}
        <div className="ex-fields">
          <label>
            标的类型
            <select
              value={kind}
              onChange={(e) => {
                setKind(e.target.value);
                setCode("");
                setFilter("");
              }}
            >
              <option value="stock">股票</option>
              <option value="index">指数</option>
            </select>
          </label>
          <label>
            {kind === "stock" ? "股票" : "指数"}
            <select
              disabled={!choices.length}
              value={instrument?.code || ""}
              onChange={(e) => setCode(e.target.value)}
            >
              {!choices.length && (
                <option value="">
                  {query ? "没有匹配的证券" : "此版本没有该类标的"}
                </option>
              )}
              {choices.map((i) => (
                <option key={i.code} value={i.code}>
                  {i.name} · {i.code}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="ex-fields">
          <label>
            开始日期
            <input
              required
              type="date"
              min={calendar[0]}
              max={calendar.at(-1)}
              value={start}
              onChange={(e) => setStart(e.target.value)}
            />
          </label>
          <label>
            结束日期
            <input
              required
              type="date"
              min={start || calendar[0]}
              max={calendar.at(-1)}
              value={end}
              onChange={(e) => setEnd(e.target.value)}
            />
          </label>
        </div>
      </fieldset>
      {valid ? (
        <p className="ex-preview">
          {instrument.name} · {dates[0]} 至 {dates.at(-1)} · {dates.length}{" "}
          个交易日
          <br />
          <small>
            每行一个交易日，包含
            {kind === "stock" ? "原始收盘价（元）" : "收盘点位（点）"}
            、证券代码和数据版本。缺失行情留空。
          </small>
        </p>
      ) : (
        <p role="status">
          {!instrument
            ? query
              ? "没有匹配的证券，请换一个名称或代码。"
              : "此版本没有可选标的，可更换类型或版本。"
            : "请选择数据覆盖范围内含有交易日的起止日期。"}
        </p>
      )}
      <button
        className="button primary"
        type="submit"
        disabled={!valid || busy}
      >
        {busy ? "正在读取行情…" : "下载行情 CSV"}
      </button>
      {message && <p role="status">{message}</p>}
      {error && (
        <p className="message error" role="alert">
          {error}
        </p>
      )}
    </form>
  );
}

const recordKinds = {
  factor: "因子研究",
  strategy: "策略回测",
  macro: "宏观观察",
  combo: "组合回测",
  backtest: "账户回测",
  research: "因子比较",
  rolling: "滚动验证",
  macro_compare: "宏观分组比较",
  labels: "逐股收益标签研究",
  archive: "历史回测",
  snapshot: "快照研究",
  v04: "研究报告",
};
function recordStatus(status) {
  return status === "partial" ? "部分完成" : statusLabels[status] || status;
}
const armTitles = {
  base: "基础策略",
  factor_strategy: "策略 + 因子",
  with_macro: "策略 + 因子 + 宏观时段",
  factor: "独立因子",
};
const fileKinds = [
  ["results.zip", "完整结果 ZIP"],
  ["factor-rows.csv", "因子逐股明细 CSV"],
  ["daily-", "逐日账本 JSONL"],
  ["trades-", "逐笔成交 JSONL"],
  ["decisions-", "候选与决策 JSONL"],
  ["execution-outcomes-", "成交与未成交原因 JSONL"],
  ["report-", "绩效报告 JSON"],
  ["preflight-run.json", "数据缺口报告 JSON"],
];

function ResearchExport({ setPage, route }) {
  const [search, setSearch] = useState(""),
    [offset, setOffset] = useState(0);
  const select = (row) =>
    setPage("settings", {
      section: "exports",
      mode: "research",
      ...(row ? { source: row.source, record: row.id } : {}),
    });
  const selected = !!(route.source && route.record);
  const list = useRead(
    "/workbench/history?" +
      new URLSearchParams(
        selected
          ? { source: route.source, q: route.record, limit: 100 }
          : { q: search.trim(), offset, limit: 8 },
      ),
  );
  const record =
    selected &&
    list.value?.items.find(
      (x) => x.id === route.record && x.source === route.source,
    );
  if (selected && !record)
    return !list.value ? (
      <Pending result={list} />
    ) : (
      <>
        <p>找不到这条研究记录，可重新选择。</p>
        <button className="table-link" onClick={() => select(null)}>
          返回选择研究记录
        </button>
      </>
    );
  if (record)
    return (
      <>
        <button className="table-link" onClick={() => select(null)}>
          返回选择研究记录
        </button>
        <h2>{record.title}</h2>
        <p>
          {recordKinds[record.type] || recordKinds[record.source] || "日线研究"}{" "}
          · {recordStatus(record.status)}
        </p>
        <p>
          {record.type === "factor"
            ? "报告含当次因子代码或公式、研究参数、逐股因子值和分组结果。独立因子检验没有账户成交。"
            : record.type === "macro"
              ? "报告含观察时段、个股和指数的逐日表现，以及保存的研究结论。"
              : ["research", "rolling", "labels", "macro_compare"].includes(record.type)
                ? "报告收录本次研究的参数、已保存的指标和原始结果，可从报告目录查看逐项明细。"
                : "报告按当次冻结记录整理策略与因子代码、逐笔模拟交割单、逐日账本和相关股票详情。缺少的历史材料会列在报告中。"}
        </p>
        <ResearchReportDownload
          key={record.source + record.id}
          source={record.source}
          identity={record.id}
          title={record.title}
          status={record.status}
        />
        <details>
          <summary>只下载某一份原始文件</summary>
          <ResultFiles key={record.source + record.id} record={record} />
        </details>
        <button
          className="table-link"
          onClick={() => openRecord(record, setPage)}
        >
          打开这次研究，查看过程与结论
        </button>
      </>
    );
  return (
    <>
      <h2>选择要生成报告的研究</h2>
      <p>
        按名称或研究问题找到记录，再下载整份
        ZIP。解压后打开「研究报告.html」即可阅读。
      </p>
      <label>
        按名称、研究问题或结论查找
        <input
          type="search"
          value={search}
          onChange={(e) => {
            setSearch(e.target.value);
            setOffset(0);
          }}
        />
      </label>
      {!list.value ? (
        <Pending result={list} />
      ) : (
        <>
          {!list.value.total && (
            <p>
              {search
                ? "没有匹配的记录。请换个名称或清空搜索。"
                : "这里还没有研究记录。完成一次研究后，可以回来下载结果。"}
            </p>
          )}
          {list.value.items.map((it) => (
            <button
              key={it.source + it.id}
              className="ex-record"
              onClick={() => select(it)}
            >
              <span>
                <strong>{it.title}</strong>
                <small>
                  {recordKinds[it.type] || recordKinds[it.source] || "日线研究"}{" "}
                  ·{" "}
                  {it.start && it.end
                    ? it.start + " 至 " + it.end
                    : formatTime(it.created_at)}{" "}
                  · {recordStatus(it.status)}
                </small>
              </span>
              <span>选择 ›</span>
            </button>
          ))}
          {list.value.total > 8 && (
            <div className="wk-links">
              <button disabled={!offset} onClick={() => setOffset(offset - 8)}>
                上一页
              </button>
              <span>
                {offset + 1}–{offset + list.value.items.length} /{" "}
                {list.value.total}
              </span>
              <button
                disabled={offset + 8 >= list.value.total}
                onClick={() => setOffset(offset + 8)}
              >
                下一页
              </button>
            </div>
          )}
        </>
      )}
    </>
  );
}

function ResultFiles({ record }) {
  const id = encodeURIComponent(record.id);
  if (record.source === "snapshot" || record.source === "v04")
    return (
      <div className="ex-downloads">
        <a
          className="button secondary"
          download={record.title + ".json"}
          href={
            record.source === "snapshot"
              ? "/api/v1/runs/" + id
              : "/api/v1/v04/runs/" + id + "/export?table=all"
          }
        >
          下载完整研究记录 JSON
        </a>
      </div>
    );
  return <StoredFiles record={record} />;
}

function StoredFiles({ record }) {
  const id = encodeURIComponent(record.id);
  const path =
    record.source === "archive"
      ? "/workbench/archives/" +
        record.id.split("/").map(encodeURIComponent).join("/")
      : record.source === "daily"
        ? "/daily-backtests/" + id
        : "/research-runs/" + id;
  const result = useRead(path);
  if (!result.value) return <Pending result={result} />;
  const data = result.value;
  const groups =
    record.source === "research"
      ? data.children.map((arm) => ({
          title: armTitles[arm.role],
          files: arm.downloads || [],
          url: "/daily-backtests/" + encodeURIComponent(arm.id),
        }))
      : [{ files: data.files || data.downloads || [], url: path }];
  return (
    <>
      {record.source === "research" && (
        <div className="ex-downloads">
          <a
            className="button secondary"
            href={"/api/v1" + path}
            download={record.title + ".json"}
          >
            {data.type === "macro"
              ? "下载区间观察与研究结论 JSON"
              : "下载版本、参数与研究结论 JSON"}
          </a>
        </div>
      )}
      {groups.map((g, i) => {
        const matched = fileKinds
          .map(([prefix, label]) => ({
            file: g.files.find((f) => f.startsWith(prefix)),
            label,
          }))
          .filter((x) => x.file);
        return (
          <div key={g.url} className="ex-group">
            {groups.length > 1 && <h3>{g.title || "研究组 " + (i + 1)}</h3>}
            {matched.length ? (
              <div className="ex-downloads">
                {matched.map(({ file, label }) => (
                  <a
                    key={file}
                    className="button secondary"
                    download
                    href={
                      "/api/v1" + g.url + "/files/" + encodeURIComponent(file)
                    }
                  >
                    {label}
                  </a>
                ))}
              </div>
            ) : (
              <p>
                {isActive(record.status)
                  ? "任务仍在运行，完成后可下载结果。"
                  : "本组尚无可下载的明细，可打开研究核对状态。"}
              </p>
            )}
          </div>
        );
      })}
    </>
  );
}
