import React, { useEffect, useRef, useState } from "react";
import { api } from "./api";
import "./TusharePull.css";
import { AccountPoints, TushareSelection } from "./TushareSelection.jsx";

const labels = {
  queued: "等待执行",
  running: "正在拉取",
  pausing: "正在暂停",
  paused: "已暂停",
  blocked: "需要处理",
  completed: "版本已就绪",
  raw: "原始资料已保存",
  partial: "部分数据已保存",
  unavailable: "所选接口未完成",
};
const active = (job) => ["running", "queued", "pausing"].includes(job?.status);
const fraction = (job) =>
  job.progress ?? (job.total ? job.done / job.total : 0);
const pct = (job) => Math.floor(fraction(job) * 100);

function usePullState() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [generation, setGeneration] = useState(0);
  useEffect(() => {
    let live = true,
      timer;
    const load = async () => {
      try {
        const result = await api("/tushare-pull");
        if (live) {
          setData(result);
          setError("");
          if (active(result.job)) timer = setTimeout(load, 1400);
        }
      } catch (cause) {
        if (live) setError(cause.message);
      }
    };
    load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [generation]);
  return { data, error, refresh: () => setGeneration((n) => n + 1) };
}

export function TusharePullStatus({ onOpen }) {
  const { data, error, refresh } = usePullState();
  const job = data?.job;
  return (
    <section className="ts-pull-summary">
      <div>
        <strong>Tushare 数据拉取</strong>
        <p role="status">
          {error ||
            (job
              ? labels[job.status] +
                " · " +
                pct(job) +
                "% · " +
                (job.version === 2 && job.purpose === "catalog"
                  ? job.completed_groups + " / " + job.groups.length + " 项"
                  : job.done + " / " + job.total + " 批")
              : data
                ? "暂无拉取任务"
                : "正在读取…")}
        </p>
      </div>
      {error ? (
        <button type="button" onClick={refresh}>
          重新读取
        </button>
      ) : (
        <button type="button" onClick={onOpen}>
          {job ? "查看拉取记录" : "配置数据源"}
        </button>
      )}
    </section>
  );
}

export function TusharePull() {
  const { data, error, refresh } = usePullState();
  const [token, setToken] = useState(""),
    [changing, setChanging] = useState(false);
  const [busy, setBusy] = useState(""),
    [feedback, setFeedback] = useState("");
  const [older, setOlder] = useState(false);
  const startRequest = useRef(null);
  const progressBox = useRef(null);
  const [started, setStarted] = useState("");
  const profile = data?.profile,
    job = data?.job;
  const locked = active(job);
  useEffect(() => {
    if (started && job?.id === started && progressBox.current) {
      progressBox.current.focus({ preventScroll: true });
      progressBox.current.scrollIntoView({ block: "nearest" });
      setStarted("");
    }
  }, [started, job?.id]);
  const apply = async (action, path, body) => {
    setBusy(action);
    setFeedback("");
    try {
      const result = await api("/tushare-pull/" + path, body);
      if (action === "start") setStarted(result.id);
      if (action === "verify") {
        setToken("");
        setChanging(false);
        startRequest.current = null;
      }
      refresh();
    } catch (cause) {
      setFeedback(cause.message);
    } finally {
      setBusy("");
    }
  };
  const startPull = (body) => {
    const key = JSON.stringify([job?.id, body]);
    if (startRequest.current?.key !== key) {
      startRequest.current = {
        key,
        id: crypto.randomUUID().replaceAll("-", ""),
      };
    }
    apply("start", "start", { ...body, request_id: startRequest.current.id });
  };
  const control = (record, button) => {
    const operation = active(record) ? "pause" : "resume";
    return (
      <button
        type="button"
        className="button secondary"
        disabled={
          Boolean(busy) ||
          record.status === "pausing" ||
          (!active(record) && locked)
        }
        onClick={() => apply(operation, record.id + "/" + operation, {})}
      >
        {button}
      </button>
    );
  };
  const renderJob = (record) => (
    <div className="ts-pull-job" key={record.id}>
      <div className="ts-pull-line">
        <strong>{labels[record.status]}</strong>
        <span>{pct(record)}%</span>
      </div>
      <progress
        max={1}
        value={fraction(record)}
        aria-label="Tushare 拉取进度"
      />
      <div className="ts-pull-line">
        <span>
          {record.group_title || data.groups[record.group]} ·{" "}
          {record.completed_groups} / {record.groups.length}{" "}
          {record.version === 2 ? "项已处理" : "类完成"}
        </span>
        <span>
          {record.version === 2 && record.purpose === "catalog"
            ? record.batch_total && active(record)
              ? "当前接口 " +
                record.batch_index +
                " / " +
                record.batch_total +
                " 批"
              : "已完成 " +
                record.done +
                " 批" +
                (record.saved_rows != null
                  ? " · " + record.saved_rows.toLocaleString("zh-CN") + " 行"
                  : "")
            : record.done + " / " + record.total + " 批"}
        </span>
      </div>
      <p role="status">{record.message}</p>
      <small>
        {record.start} 至 {record.end} · {record.scope}
        {record.securities != null
          ? (record.version === 2 ? " · 区间市场名录 " : " · 目标股票 ") +
            record.securities.toLocaleString("zh-CN") +
            " 只"
          : ""}
        {record.explicit_codes?.length > 0 &&
          " · 接口指定代码 " + record.explicit_codes.join("、")}
      </small>
      {(active(record) || ["paused", "blocked"].includes(record.status)) &&
        control(record, active(record) ? "暂停拉取" : "继续拉取")}
      {!!record.issues?.length && (
        <details>
          <summary>查看未完成的接口（{record.issues.length}）</summary>
          {record.issues.map((issue) => (
            <p key={issue.api}>
              {issue.name} · {issue.api} · {issue.message} 已保存{" "}
              {issue.completed_batches ?? 0} 批。
            </p>
          ))}
        </details>
      )}
      {["completed", "raw", "partial", "unavailable", "blocked"].includes(
        record.status,
      ) && (
        <details>
          <summary>本机存放位置</summary>
          <code>{record.raw_path}</code>
        </details>
      )}
    </div>
  );
  if (data?.restricted)
    return (
      <section className="panel ts-pull">
        <h2>Tushare 数据拉取</h2>
        <p>
          本工作区使用已登记的历史资料更新。请在数据更新中查看已有配置与任务。
        </p>
      </section>
    );
  return (
    <section className="panel ts-pull" aria-label="Tushare 数据拉取">
      <h2>Tushare 数据拉取</h2>
      {(error || feedback) && (
        <div role="alert">
          <p>{feedback || error}</p>
          {error && (
            <button type="button" onClick={refresh}>
              重新读取
            </button>
          )}
        </div>
      )}
      {!data && !error && <p role="status">正在读取数据源…</p>}
      {data &&
        (!profile || changing ? (
          <form
            onSubmit={(event) => {
              event.preventDefault();
              apply(
                "verify",
                "verify",
                token.trim() ? { token: token.trim() } : {},
              );
            }}
          >
            <label>
              Tushare Token
              <input
                type="password"
                value={token}
                autoComplete="off"
                spellCheck="false"
                disabled={Boolean(busy)}
                placeholder={
                  data.credential_present
                    ? "留空可校验钥匙串中已有的 Token"
                    : "粘贴你的 Token"
                }
                onChange={(event) => setToken(event.target.value)}
              />
            </label>
            <div className="ts-pull-actions">
              <button
                className="button primary"
                disabled={
                  Boolean(busy) || (!token.trim() && !data.credential_present)
                }
              >
                {busy === "verify" ? "正在校验…" : "校验 Token"}
              </button>
              {changing && (
                <button
                  type="button"
                  className="button secondary"
                  disabled={Boolean(busy)}
                  onClick={() => {
                    setToken("");
                    setChanging(false);
                  }}
                >
                  取消更换
                </button>
              )}
            </div>
            <p role="status">
              {busy === "verify"
                ? "正在向 Tushare 逐类核验访问权限。"
                : "校验通过后存入这台 Mac 的钥匙串。"}
            </p>
          </form>
        ) : (
          <>
            <div className="ts-pull-line">
              <span>
                <strong>Token 已校验</strong>
              </span>
              <button
                className="button secondary"
                disabled={locked || Boolean(busy)}
                type="button"
                onClick={() => setChanging(true)}
              >
                更换或重新校验
              </button>
            </div>
            <AccountPoints profile={profile} refresh={refresh} />
          </>
        ))}
      {job && (
        <div ref={progressBox} tabIndex={-1} aria-label="本次同步进度">
          {renderJob(job)}
        </div>
      )}
      {data && !changing && (
        <TushareSelection
          key={profile?.selection_key || "catalog"}
          data={data}
          profile={profile}
          locked={locked}
          busy={busy}
          onStart={startPull}
        />
      )}
      {feedback && (
        <div role="status" className="message error">
          {feedback}
        </div>
      )}
      {data?.history?.length > 0 && (
        <details
          open={older}
          onToggle={(event) => setOlder(event.currentTarget.open)}
        >
          <summary>历史拉取记录（{data.history.length}）</summary>
          {older && data.history.map(renderJob)}
        </details>
      )}
    </section>
  );
}
