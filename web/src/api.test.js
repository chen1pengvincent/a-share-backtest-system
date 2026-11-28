import test from "node:test";
import assert from "node:assert/strict";
import { api, openSession, storedRunJSON } from "./api.js";

test("启动凭证立即移除；重连读取 cookie；修改附 CSRF 并保持同源", async () => {
  const originalFetch = globalThis.fetch,
    originalWindow = globalThis.window;
  const calls = [];
  globalThis.window = {
    location: { hash: "#nonce=one-use-test-value", pathname: "/", search: "" },
    history: {
      replaceState(_state, _title, path) {
        assert.equal(path, "/");
        globalThis.window.location.hash = "";
      },
    },
  };
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    return new Response(JSON.stringify({ csrf: "session-test-csrf" }), {
      status: 200,
    });
  };
  try {
    await openSession();
    assert.equal(window.location.hash, "");
    assert.equal(calls[0].options.method, "POST");
    assert.deepEqual(JSON.parse(calls[0].options.body), {
      nonce: "one-use-test-value",
    });
    await openSession();
    assert.equal(calls[1].options.method, "GET");
    await api("/backtests", { parameters: { initial_cash: "1000000.00" } });
    assert.equal(calls[2].options.headers["X-CSRF-Token"], "session-test-csrf");
    assert.equal(calls[2].options.credentials, "same-origin");
    assert.equal(calls[2].options.cache, "no-store");
    assert.equal(calls[2].url, "/api/v1/backtests");
  } finally {
    globalThis.fetch = originalFetch;
    globalThis.window = originalWindow;
  }
});
test("无法识别的响应不向用户泄露原始内容", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () =>
    new Response("untrusted-sensitive-raw-content", { status: 502 });
  try {
    await assert.rejects(
      () => api("/state"),
      (error) =>
        error.message.includes("HTTP 502") &&
        !error.message.includes("untrusted-sensitive-raw-content"),
    );
  } finally {
    globalThis.fetch = originalFetch;
  }
});
test("原始运行导出保留浮点写法、金额字符串和原始字节", async () => {
  const originalFetch = globalThis.fetch;
  const raw = '{"nav":1.0,"return":0.0,"cash":"1000000.00","tiny":1e-09}';
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/runs/run-example");
    assert.equal(options.credentials, "same-origin");
    return new Response(raw, { status: 200 });
  };
  try {
    assert.equal(await storedRunJSON("run-example"), raw);
    assert.notEqual(JSON.stringify(JSON.parse(raw)), raw);
    globalThis.fetch = async () => new Response("private-error", { status: 500 });
    await assert.rejects(() => storedRunJSON("run-example"), /HTTP 500/);
  } finally { globalThis.fetch = originalFetch; }
});
