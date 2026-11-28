import React, { useState } from "react";
import { api, downloadJSON } from "./api.js";

const example = {
  name: "请改为已确认的规则名称",
  conditions: [
    {
      series_id: "请填写指标标识",
      operator: "gte",
      threshold: "0",
      expected_unit: "请填写原始单位",
    },
  ],
  combination: "all",
  max_age_days: 40,
  reason: "请记录为何采用这些条件及适用范围",
};
export function V04MacroRules({ observations, sources, rules, onSaved }) {
  const [name, setName] = useState(""),
    [text, setText] = useState(JSON.stringify(example, null, 2)),
    [busy, setBusy] = useState(false),
    [message, setMessage] = useState(""),
    [error, setError] = useState("");
  const act = async (fn, success) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await fn();
      await onSaved();
      setMessage(success);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>单独登记可引用的宏观原件与放行规则</h2>
      </div>
      <p className="v04-note">
        研究结论不会自动变成放行规则。原件与规则分别保存为明确版本，建立联动账户时再显式绑定规则；日常计划由服务器按规则核验原件，不接受手填“允许”。今后逐日模拟仅认可判断时点前本地登记的当时原件。
      </p>
      {error && (
        <p className="notice danger" role="alert">
          {error}
        </p>
      )}
      {message && (
        <p className="notice success" role="status">
          {message}
        </p>
      )}
      <div className="v04-columns">
        <div>
          <h3>将上方资料清单保存为来源版本</h3>
          <label className="field">
            <span>宏观来源版本名称</span>
            <input value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <p className="small muted">
            当前清单 {observations.length}{" "}
            条。研究原件的公开、取得、修订时间会保留；保存时间由服务器记录。
          </p>
          <button
            className="button secondary"
            disabled={busy || !name.trim() || !observations.length}
            onClick={() =>
              act(
                () =>
                  api("/v04/macro/sources", {
                    name: name.trim(),
                    observations,
                  }),
                "宏观原件版本已保存，可在每日计划明确选择。",
              )
            }
          >
            保存这份宏观来源版本
          </button>
        </div>
        <div>
          <h3>登记明确的放行规则</h3>
          <p className="small muted">
            下面是结构模板。每条条件须指明指标、比较方向、阈值与单位；首版要求全部条件同时满足，并限定资料最大时效。
          </p>
          <label className="field">
            <span>宏观规则 JSON</span>
            <textarea
              rows={14}
              className="code-editor"
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
          </label>
          <button
            className="button secondary"
            disabled={busy}
            onClick={() =>
              act(() => {
                let definition;
                try {
                  definition = JSON.parse(text);
                } catch {
                  throw new Error("规则不是有效JSON，请检查括号、引号和逗号。");
                }
                if (
                  JSON.stringify(definition).includes("请填写") ||
                  JSON.stringify(definition).includes("请改为") ||
                  JSON.stringify(definition).includes("请记录")
                )
                  throw new Error("请先将结构模板替换为已确认的规则。");
                return api("/v04/macro/rules", { definition });
              }, "规则版本已保存；只有建立账户时明确绑定才会参与该账户日常计划。")
            }
          >
            校验并保存规则版本
          </button>
        </div>
      </div>
      <details className="v04-json">
        <summary>已保存来源与规则版本</summary>
        <pre>{JSON.stringify({ sources, rules }, null, 2)}</pre>
      </details>
      <button
        className="button secondary"
        onClick={() =>
          downloadJSON("v04-macro-versions.json", { sources, rules })
        }
      >
        导出来源与规则版本清单
      </button>
    </section>
  );
}
