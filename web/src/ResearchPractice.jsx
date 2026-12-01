import React, { useEffect, useState } from "react";
import { api } from "./api.js";

export function ResearchPractice({ onNavigate, compact = false, onReady }) {
  const [panel, setPanel] = useState(null),
    [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [retry, setRetry] = useState(0);
  useEffect(() => {
    let live = true;
    api("/research-practice")
      .then((value) => {
        if (live) {
          setPanel(value.panel);
          setError("");
        }
      })
      .catch((e) => {
        if (live) setError(e.message);
      })
      .finally(() => {
        if (live) setLoaded(true);
      });
    return () => {
      live = false;
    };
  }, [retry]);
  async function create() {
    setError("");
    setBusy(true);
    try {
      const result = await api("/research-practice", {});
      setPanel(result.panel);
      onReady?.(result.panel);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="panel" aria-label="合成练习数据">
      <div className="panel-head">
        <h2>合成练习数据</h2>
      </div>
      <p>
        用四只虚构股票和一个合成指数，练习因子分组、策略成交、宏观观察和组合对照。
      </p>
      {!compact && (
        <p className="muted">
          行情覆盖 2025-02-05 至 2025-04-03，每只股票每日成交量 200
          万股。练习价格和成交只用于检验操作与计算。
        </p>
      )}
      {error && (
        <p role="alert">
          {error}{" "}
          <button type="button" onClick={() => setRetry((i) => i + 1)}>
            重新检查
          </button>
        </p>
      )}
      {!loaded ? (
        <p role="status">正在检查练习资料…</p>
      ) : (
        <div className="wk-links">
          {panel ? (
            <>
              <span role="status">已准备 · 四只虚构股票</span>
              <button
                type="button"
                onClick={() =>
                  onNavigate("runs", { type: "factor", dataset: panel.id })
                }
              >
                使用练习数据开始研究
              </button>
            </>
          ) : (
            <button type="button" disabled={busy || !!error} onClick={create}>
              {busy ? "正在生成练习数据…" : "生成合成练习数据"}
            </button>
          )}
        </div>
      )}
      {!compact && (
        <details>
          <summary>练习区间与参数</summary>
          <p>
            练习可用 2025-03-10 至 03-28，之前的交易日留作预热。试用 5 日动量、2
            组和 2 日持有期。宏观时段可取 03-17 至
            03-21，指数选择“合成练习指数”。
          </p>
        </details>
      )}
    </section>
  );
}
