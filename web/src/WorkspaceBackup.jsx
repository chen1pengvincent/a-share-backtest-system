import React, { useEffect, useRef, useState } from "react";
import { api } from "./api.js";
import { formatTime, isActive, statusLabels } from "./contracts.js";

function bytes(n) {
  if (n == null) return "";
  return n >= 1024 * 1024
    ? (n / (1024 * 1024)).toFixed(1) + " MB"
    : Math.ceil(n / 1024) + " KB";
}

export function WorkspaceBackup() {
  const [history, setHistory] = useState(null),
    [problem, setProblem] = useState("");
  const [revision, reload] = useState(0),
    [offset, setOffset] = useState(0);
  const [submitting, setSubmitting] = useState(false),
    lock = useRef(false);
  const [source, setSource] = useState("recent"),
    [path, setPath] = useState("");
  const [notice, setNotice] = useState(""),
    [actionError, setActionError] = useState("");
  const [activeTask, setActiveTask] = useState(null);
  useEffect(() => {
    let mounted = true,
      timer;
    async function read() {
      try {
        const data = await api("/migrations/tasks?limit=5&offset=" + offset);
        if (!mounted) return;
        setHistory(data);
        setProblem("");
        if (data.tasks.some((t) => isActive(t.status)))
          timer = setTimeout(read, 1200);
      } catch (e) {
        if (mounted) setProblem(e.message);
      }
    }
    setHistory(null);
    setProblem("");
    read();
    return () => {
      mounted = false;
      clearTimeout(timer);
    };
  }, [offset, revision]);
  async function submit(kind, body) {
    if (lock.current) return;
    lock.current = true;
    setSubmitting(true);
    setNotice("");
    setActionError("");
    try {
      const result = await api("/migrations/" + kind, body);
      setActiveTask(result.task_id);
      setNotice(
        kind === "export"
          ? "已提交备份，文件生成后可在下方下载。"
          : "已提交还原，新工作区的位置将显示在下方。",
      );
      setOffset(0);
      reload((n) => n + 1);
    } catch (e) {
      setActionError(e.message);
    } finally {
      lock.current = false;
      setSubmitting(false);
    }
  }
  const latest = history?.latest_export;
  const archivePath =
    source === "recent" && latest ? latest.result.path : path.trim();
  const current = history?.tasks.find((t) => t.id === activeTask);
  const pending = history?.tasks.some((t) => isActive(t.status));
  const disabled = submitting || !history || !!pending || !!problem;
  return (
    <>
      <h2>备份研究工作区</h2>
      <p>将因子、策略版本、草稿、结论和已登记的研究资料保存为一个 ZIP 文件。</p>
      <p className="ex-note">
        本机行情库、Tushare
        拉取的原始文件和独立日线回测的逐日文件需另外保留。备份不含
        Token。要带走某次回测的逐日明细，请选择「完整研究报告」。
      </p>
      <div className="ex-downloads">
        <button
          className="button primary"
          disabled={disabled}
          onClick={() => submit("export", {})}
        >
          创建工作区备份
        </button>
        {latest && (
          <a className="button secondary" href={latest.download_url} download>
            下载最近备份 ZIP
          </a>
        )}
      </div>
      {latest && (
        <small>
          最近可下载的备份 · {formatTime(latest.updated_at)} ·{" "}
          {bytes(latest.result.bytes)}
        </small>
      )}
      {notice && (!current || isActive(current.status)) && (
        <p role="status">{notice}</p>
      )}
      {actionError && (
        <p className="message error" role="alert">
          {actionError}
        </p>
      )}
      <details>
        <summary>从已有备份恢复到新工作区</summary>
        <form
          className="ex-form"
          onSubmit={(e) => {
            e.preventDefault();
            if (archivePath) submit("import", { path: archivePath });
          }}
        >
          <p>
            系统先校验
            ZIP，再创建新目录。当前打开的工作区继续保留，恢复的账户调度默认关闭。
          </p>
          {latest && (
            <label>
              使用哪个备份
              <select
                value={source}
                onChange={(e) => setSource(e.target.value)}
              >
                <option value="recent">
                  本机最近的备份 · {formatTime(latest.updated_at)}
                </option>
                <option value="path">另一份本地备份</option>
              </select>
            </label>
          )}
          {(!latest || source === "path") && (
            <label>
              备份 ZIP 在这台 Mac 上的完整路径
              <input
                placeholder="/Users/…/Downloads/workspace-….lqw.zip"
                value={path}
                onChange={(e) => setPath(e.target.value)}
                required
              />
              <small>在 Finder 中选中文件，按 ⌥⌘C 复制路径后粘贴。</small>
            </label>
          )}
          <button
            type="submit"
            className="button secondary"
            disabled={disabled || !archivePath}
          >
            校验并创建恢复工作区
          </button>
        </form>
      </details>
      <section className="ex-history" aria-label="备份和恢复记录">
        <h3>备份和恢复记录</h3>
        {problem && (
          <p className="message error" role="alert">
            {problem}{" "}
            <button className="table-link" onClick={() => reload((n) => n + 1)}>
              重新读取
            </button>
          </p>
        )}
        {!history && !problem && <p role="status">正在读取任务…</p>}
        {history && !history.tasks.length && (
          <p>还没有记录。创建第一份备份后，可以在这里找到 ZIP。</p>
        )}
        {history?.tasks.map((t) => (
          <Transfer key={t.id} task={t} />
        ))}
        {(offset > 0 || history?.next_offset != null) && (
          <div className="wk-links">
            <button
              onClick={() => setOffset(Math.max(0, offset - 5))}
              disabled={!offset}
            >
              较新记录
            </button>
            <button
              disabled={history?.next_offset == null}
              onClick={() => setOffset(history.next_offset)}
            >
              较早记录
            </button>
          </div>
        )}
      </section>
    </>
  );
}

function Transfer({ task: t }) {
  const backup = t.kind === "export",
    good = t.status === "succeeded",
    result = t.result || {};
  const title =
    (backup ? "备份" : "恢复") + " · " + (statusLabels[t.status] || t.status);
  const detail =
    t.error?.message ||
    (typeof t.error === "string" ? t.error : null) ||
    t.message;
  return (
    <div className="ex-transfer">
      <div>
        <strong>{title}</strong>
        <small>
          {formatTime(t.created_at)}
          {backup && good ? " · " + bytes(result.bytes) : ""}
        </small>
      </div>
      {isActive(t.status) && (
        <p role="status">
          {t.status === "queued"
            ? "等待后台进程处理。"
            : "正在校验和处理工作区文件。"}
        </p>
      )}
      {backup &&
        good &&
        (t.download_url ? (
          <a className="table-link" href={t.download_url} download>
            下载这份 ZIP
          </a>
        ) : (
          <p>原备份文件已移走，可用保存的副本恢复，或创建新备份。</p>
        ))}
      {good && result.path && (
        <details>
          <summary>
            {backup ? "查看本机保存位置" : "查看新工作区位置与打开方法"}
          </summary>
          <code>{result.path}</code>
          {!backup && (
            <p>
              在项目目录执行{" "}
              <code>
                {"./.venv/bin/ashare web --port 0 --workspace '" +
                  result.path.replaceAll("'", "'\\''") +
                  "'"}
              </code>{" "}
              即可打开这个工作区。
            </p>
          )}
        </details>
      )}
      {!good && !isActive(t.status) && (
        <p role="alert">
          {detail || "任务未完成，请核对备份路径或磁盘空间后重试。"}
        </p>
      )}
    </div>
  );
}
