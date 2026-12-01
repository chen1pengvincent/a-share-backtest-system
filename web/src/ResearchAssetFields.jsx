import React from "react";

export const assetNames = {
  factor: "因子",
  strategy: "策略",
  "macro-period": "宏观时段",
  combo: "组合配置",
};
export const useLabels = {
  display: "仅展示",
  rank: "排序",
  filter: "筛选",
  position: "调整仓位",
  exit: "触发退出",
};
const operators = [">", ">=", "<", "<=", "=="];
const factorKinds = {
  momentum: "区间涨幅",
  ma_gap: "价格偏离均线",
  volatility: "收益波动率",
  field: "单项行情字段",
  python: "Python 自定义",
};
const strategyKinds = {
  momentum: "动量条件",
  price_above_ma: "价格高于均线",
  bbi_pullback: "BBI 回踩",
  python: "Python 策略",
};
export const briefVersion = (row) =>
  String(row?.version || row?.id || "").slice(-10);
export const formatTime = (value) =>
  value
    ? new Date(value).toLocaleString("zh-CN", {
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        timeZone: "Asia/Shanghai",
        hour12: false,
      })
    : "";
export const pretty = (value) => JSON.stringify(value, null, 2);

export function AssetChoice({ label, value, rows, onChange }) {
  return (
    <label>
      {label}
      <select
        aria-label={label}
        value={value || ""}
        onChange={(event) => onChange(event.target.value)}
      >
        <option value="">选择已保存版本</option>
        {rows.map((row) => (
          <option key={row.id} value={row.id}>
            {row.name} · {formatTime(row.created_at)} · {briefVersion(row)} ·{" "}
            {row.id.slice(-4)}
          </option>
        ))}
      </select>
    </label>
  );
}
const optionList = (choices) =>
  Object.entries(choices).map(([id, title]) => (
    <option key={id} value={id}>
      {title}
    </option>
  ));
export function newLayer(use = "rank") {
  const rules = {
    rank: { direction: "descending" },
    filter: { filter: { operator: ">", threshold: "0" } },
    display: {},
    position: {
      position: {
        intercept: "0.1",
        slope: "0.1",
        min: "0",
        max: "0.3",
        rebalance_existing: false,
      },
    },
    exit: { exit: { operator: "<", threshold: "0", fraction: "1" } },
  };
  return { uses: [use], ...rules[use] };
}
function decimalField(label, value, onChange) {
  return (
    <label>
      {label}
      <input
        type="text"
        inputMode="decimal"
        value={value ?? ""}
        onChange={(e) => onChange(e.target.value)}
      />
    </label>
  );
}
export function LayerFields({ layer, update, combo = false }) {
  const selected = layer.uses || [],
    use = selected[0];
  if (selected.length !== 1)
    return (
      <p>
        这个因子同时用于{selected.map((s) => useLabels[s]).join("、")}
        。可在完整定义中编辑各项规则。
      </p>
    );
  const area = (k, v) => update({ ...layer, [k]: v });
  function nested(k, f, v) {
    area(k, { ...layer[k], [f]: v });
  }
  const uses = combo
    ? { rank: useLabels.rank, filter: useLabels.filter }
    : useLabels;
  return (
    <div className="asset-grid">
      <label>
        在此处的用途
        <select
          aria-label="在此处的用途"
          value={use}
          onChange={(e) =>
            update({
              ...newLayer(e.target.value),
              ...(layer.factor ? { factor: layer.factor } : {}),
            })
          }
        >
          {optionList(uses)}
        </select>
      </label>
      {use === "rank" && (
        <label>
          排序方向
          <select
            aria-label="排序方向"
            value={layer.direction}
            onChange={(e) => area("direction", e.target.value)}
          >
            <option value="descending">数值大优先</option>
            <option value="ascending">数值小优先</option>
          </select>
        </label>
      )}
      {(use === "filter" || use === "exit") && (
        <>
          <label>
            {use === "filter" ? "保留条件" : "退出条件"}
            <select
              aria-label={use === "filter" ? "保留条件" : "退出条件"}
              value={layer[use]?.operator}
              onChange={(e) => nested(use, "operator", e.target.value)}
            >
              {operators.map((op) => (
                <option key={op}>{op}</option>
              ))}
            </select>
          </label>
          {decimalField("因子阈值（原公式单位）", layer[use]?.threshold, (v) =>
            nested(use, "threshold", v),
          )}
          {use === "exit" &&
            decimalField("卖出比例（1 = 全部）", layer.exit?.fraction, (v) =>
              nested("exit", "fraction", v),
            )}
        </>
      )}
      {use === "position" && (
        <>
          {[
            ["intercept", "截距"],
            ["slope", "斜率"],
            ["min", "仓位下限"],
            ["max", "仓位上限"],
          ].map(([f, l]) => (
            <React.Fragment key={f}>
              {decimalField(l, layer.position?.[f], (v) =>
                nested("position", f, v),
              )}
            </React.Fragment>
          ))}
          <label>
            已有持仓
            <select
              aria-label="已有持仓"
              value={String(layer.position?.rebalance_existing)}
              onChange={(e) =>
                nested(
                  "position",
                  "rebalance_existing",
                  e.target.value === "true",
                )
              }
            >
              <option value="false">仅作用于新买入</option>
              <option value="true">同时调整已有持仓</option>
            </select>
          </label>
        </>
      )}
    </div>
  );
}
function PriceBasis({ data, onChange }) {
  return (
    <label>
      价格口径
      <select
        aria-label="价格口径"
        value={data.price_basis}
        onChange={(e) => onChange({ ...data, price_basis: e.target.value })}
      >
        <option value="adjusted">按当时已知因子复权</option>
        <option value="raw">原始价格</option>
      </select>
    </label>
  );
}
function PythonField({ data, onChange, onError }) {
  return (
    <div className="asset-source">
      <label>
        Python 源码
        <textarea
          rows={13}
          spellCheck={false}
          value={data.source ?? ""}
          onChange={(e) => onChange({ ...data, source: e.target.value })}
        />
      </label>
      <label>
        从 .py 文件读取源码
        <input
          type="file"
          accept=".py"
          onChange={async (e) => {
            const file = e.target.files[0];
            if (file)
              try {
                onChange({ ...data, source: await file.text() });
              } catch (error) {
                onError(error.message);
              }
          }}
        />
      </label>
    </div>
  );
}
export function FactorFields({ data, onChange, templates, onError }) {
  return (
    <>
      <div className="asset-grid">
        <label>
          计算方式
          <select
            aria-label="计算方式"
            value={data.kind}
            onChange={(e) => {
              const kind = e.target.value;
              const next =
                kind === "python"
                  ? { ...templates.python_factor, name: data.name }
                  : {
                      name: data.name,
                      kind,
                      price_basis: data.price_basis,
                      window: data.window,
                      ...(kind === "field" ? { field: "close" } : {}),
                    };
              onChange(next);
            }}
          >
            {optionList(factorKinds)}
          </select>
        </label>
        <label>
          历史窗口（交易日）
          <input
            type="number"
            min="1"
            max="10000"
            value={data.window ?? ""}
            onChange={(e) =>
              onChange({
                ...data,
                window: e.target.value === "" ? "" : Number(e.target.value),
              })
            }
          />
        </label>
        <PriceBasis data={data} onChange={onChange} />
        {data.kind === "field" && (
          <label>
            行情字段
            <select
              aria-label="行情字段"
              value={data.field}
              onChange={(e) => onChange({ ...data, field: e.target.value })}
            >
              {optionList({
                open: "开盘价",
                high: "最高价",
                low: "最低价",
                close: "收盘价",
                volume: "成交量",
                amount: "成交额",
                circ_mv_yuan: "流通市值（元）",
              })}
            </select>
          </label>
        )}
      </div>
      {data.kind === "python" && (
        <PythonField {...{ data, onChange, onError }} />
      )}
      <p className="asset-help">
        {
          {
            momentum:
              "比较当日收盘与窗口前的收盘价，需要窗口加一天的有效行情。",
            ma_gap: "比较当日收盘与窗口内收盘均价。",
            volatility: "计算窗口内日收益的波动，需要窗口加一天的行情。",
            field: "按所选字段取值，输入沿用已有研究引擎的数据口径。",
            python: "使用已有受控 Python 接口逐股返回因子值或缺值原因。",
          }[data.kind]
        }{" "}
        资料不足时记录原因。
      </p>
    </>
  );
}
export function StrategyFields({ data, onChange, onError }) {
  const section = (key, field, value) =>
    onChange({ ...data, [key]: { ...data[key], [field]: value } });
  const numeric = (key, field, label) => (
    <label>
      {label}
      <input
        type="number"
        min="1"
        value={data[key]?.[field] ?? ""}
        onChange={(e) =>
          section(
            key,
            field,
            e.target.value === "" ? "" : Number(e.target.value),
          )
        }
      />
    </label>
  );
  return (
    <>
      <p className="asset-help">
        基础规则 · {strategyKinds[data.kind] || data.kind}
      </p>
      <label>
        研究目的
        <input
          value={data.purpose || ""}
          onChange={(e) => onChange({ ...data, purpose: e.target.value })}
        />
      </label>
      <div className="asset-grid">
        <PriceBasis data={data} onChange={onChange} />
        {["momentum", "price_above_ma"].includes(data.kind) && (
          <>
            {numeric("entry", "window", "入场窗口（交易日）")}
            {decimalField("入场阈值（0.05 = 5%）", data.entry?.threshold, (v) =>
              section("entry", "threshold", v),
            )}
          </>
        )}
        {data.kind === "bbi_pullback" &&
          decimalField("入场 J 值阈值", data.entry?.j_threshold, (v) =>
            section("entry", "j_threshold", v),
          )}
        {numeric("portfolio", "max_positions", "最多持有股票数")}
        {numeric("portfolio", "max_buy_securities", "每日最多买入股票数")}
        {decimalField(
          "单股目标比例（0.2 = 20%）",
          data.portfolio?.target_weight,
          (v) => section("portfolio", "target_weight", v),
        )}
      </div>
      {data.kind === "python" && (
        <PythonField {...{ data, onChange, onError }} />
      )}
      <details>
        <summary>费用、仓位上限与退出</summary>
        <div className="asset-grid">
          {decimalField(
            "单股比例上限",
            data.portfolio?.max_single_weight,
            (v) => section("portfolio", "max_single_weight", v),
          )}
          {numeric("exit", "max_hold_days", "最长持有交易日")}
          {decimalField(
            "佣金比例（0.0001 = 万分之一）",
            data.execution?.commission_rate,
            (v) => section("execution", "commission_rate", v),
          )}
          {decimalField(
            "最低佣金（元）",
            data.execution?.minimum_commission,
            (v) => section("execution", "minimum_commission", v),
          )}
          {decimalField(
            "滑点（基点，10 = 0.1%）",
            data.execution?.slippage_bps,
            (v) => section("execution", "slippage_bps", v),
          )}
        </div>
      </details>
    </>
  );
}
