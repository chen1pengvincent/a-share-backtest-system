import { nonceFromLocation } from "./contracts.js";
let csrf = null;
let sessionPromise = null;
export async function api(
  path,
  body,
  method = body === undefined ? "GET" : "POST",
) {
  const headers = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET" && csrf) headers["X-CSRF-Token"] = csrf;
  let response;
  try {
    response = await fetch(`/api/v1${path}`, {
      method,
      credentials: "same-origin",
      cache: "no-store",
      headers,
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    });
  } catch {
    throw new Error(
      "无法连接本地服务。请确认应用仍在运行；本地结果不会因此删除。",
    );
  }
  const text = await response.text();
  let result;
  try {
    result = text ? JSON.parse(text) : {};
  } catch {
    throw new Error(
      `本地服务返回了无法识别的内容（HTTP ${response.status}）。`,
    );
  }
  if (!response.ok) {
    const message =
      result.error?.message ||
      (typeof result.detail === "string" ? result.detail : null) ||
      `请求未完成（HTTP ${response.status}）`;
    const error = new Error(message);
    error.code = result.error?.code || String(response.status);
    throw error;
  }
  return result;
}
export function openSession() {
  if (!sessionPromise)
    sessionPromise = (async () => {
      const nonce = nonceFromLocation(window.location);
      if (window.location.hash)
        window.history.replaceState(
          {},
          "",
          window.location.pathname + window.location.search,
        );
      const session = nonce
        ? await api("/session", { nonce })
        : await api("/session");
      if (!session.csrf)
        throw new Error("本地会话没有返回安全凭证，请从应用重新打开工作台。");
      csrf = session.csrf;
      return session;
    })().finally(() => {
      // Cache only the in-flight exchange. Reconnection must re-read the cookie.
      sessionPromise = null;
    });
  return sessionPromise;
}
export function downloadJSON(name, value) {
  const blob = new Blob([JSON.stringify(value, null, 2)], {
    type: "application/json;charset=utf-8",
  });
  downloadBlob(name, blob);
}
export async function storedRunJSON(identity) {
  let response;
  try {
    response = await fetch(`/api/v1/runs/${encodeURIComponent(identity)}`, {
      method: "GET", credentials: "same-origin", cache: "no-store",
      headers: { Accept: "application/json" },
    });
  } catch {
    throw new Error("无法连接本地服务，未导出记录。请重新连接后再试。");
  }
  if (!response.ok) throw new Error(`原始记录读取失败（HTTP ${response.status}），未导出文件。`);
  const text = await response.text();
  try { JSON.parse(text); } catch { throw new Error("原始记录格式不正确，未导出文件。"); }
  return text;
}
export async function downloadStoredRun(identity) {
  // Keep the server's numeric spelling and full record; parsing and stringifying
  // in JavaScript would rewrite 1.0 as 1 and invalidate exact replay evidence.
  const text = await storedRunJSON(identity);
  downloadBlob(`run-${identity}.json`, new Blob([text], { type: "application/json;charset=utf-8" }));
}
export function downloadBlob(name, blob) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
