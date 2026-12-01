import React, { useRef, useState } from "react";
import { downloadBlob } from "./api.js";
import { isActive } from "./contracts.js";

export function ResearchReportDownload({ source, identity, title, status }) {
  const [busy, setBusy] = useState(false),
    [notice, setNotice] = useState(""),
    [error, setError] = useState("");
  const lock = useRef(false);
  async function download() {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setNotice("");
    setError("");
    try {
      const params = new URLSearchParams({ source, identity });
      const res = await fetch("/api/v1/workbench/research-report?" + params, {
        credentials: "same-origin",
        cache: "no-store",
      });
      if (!res.ok) {
        const error = await res.json().catch(() => ({}));
        throw new Error(
          error.error?.message ||
            "报告未能生成，请检查这次研究的保存状态后重试。",
        );
      }
      const disposition = res.headers.get("content-disposition") || "";
      const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i);
      const filename = encoded
        ? decodeURIComponent(encoded[1])
        : (title || "研究") + "_完整研究报告.zip";
      downloadBlob(filename, await res.blob());
      setNotice(filename.endsWith("（部分资料）.zip")
        ? "已交给浏览器下载。解压后打开「研究报告.html」，可查看运行状态、已收录的资料和缺项。"
        : "已交给浏览器下载。解压后先打开「研究报告.html」，可从目录查看代码和各项明细。");
    } catch (e) {
      setError(
        e instanceof TypeError
          ? "本地服务连接中断。重新连接后可再次下载报告。"
          : e.message,
      );
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  const partial = [
    "interrupted",
    "failed",
    "blocked",
    "cancelled",
    "incomplete",
    "partial",
  ].includes(status);
  return (
    <div className="research-report-download">
      <button
        className="button primary"
        type="button"
        disabled={!identity || busy || isActive(status)}
        onClick={download}
      >
        {busy
          ? "正在整理报告与原件…"
          : isActive(status)
            ? "运行结束后可导出"
            : partial
              ? "下载已保存的报告与缺项 ZIP"
              : "下载完整研究报告 ZIP"}
      </button>
      {busy && (
        <small role="status">正在读取本次冻结版本、整理明细和校验文件。</small>
      )}
      {notice && <p role="status">{notice}</p>}
      {error && (
        <p role="alert" className="message error">
          {error}
        </p>
      )}
    </div>
  );
}
