import React, { useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";

const allMarkets = ["sh_main", "sz_main", "gem", "star", "bj"];
const num = (value) => Number(value).toLocaleString("zh-CN");

export function AccountPoints({ profile, refresh }) {
  const account = profile.account_details;
  const [editing, setEditing] = useState(false),
    [value, setValue] = useState(""),
    [minimum, setMinimum] = useState(false);
  const [message, setMessage] = useState(""),
    [saving, setSaving] = useState(false);
  if (!account) return null;
  async function save() {
    setSaving(true);
    try {
      await api("/tushare-pull/points", {
        points: value.trim() || null,
        at_least: minimum,
        checked_at: profile.checked_at,
      });
      setEditing(false);
      setMessage("已保存此 Token 的积分登记。");
      refresh();
    } catch (e) {
      setMessage(e.message);
    } finally {
      setSaving(false);
    }
  }
  return (
    <div className="ts-account">
      <div>
        <strong>账户积分</strong>
        <p>
          {account.reported_points != null
            ? num(account.reported_points) + " 分（个人中心登记）"
            : account.reported_floor != null
              ? num(account.reported_floor) + " 分以上（用户登记的下限）"
              : "接口未返回准确积分，可从个人中心查看并登记。"}
        </p>
        <a href={account.account_url} target="_blank" rel="noreferrer">
          打开 Tushare 个人中心 ↗
        </a>
        {" · "}
        <button
          className="table-link"
          onClick={() => {
            setEditing(!editing);
            setValue(
              String(account.reported_points ?? account.reported_floor ?? ""),
            );
            setMinimum(account.reported_floor != null);
            setMessage("");
          }}
        >
          {editing ? "收起" : "登记或修改积分"}
        </button>
        {editing && (
          <div className="ts-inline-form">
            <label>
              积分数值
              <input
                type="text"
                inputMode="numeric"
                value={value}
                onChange={(e) => setValue(e.target.value)}
              />
            </label>
            <label>
              登记方式
              <select
                value={minimum ? "minimum" : "exact"}
                onChange={(e) => setMinimum(e.target.value === "minimum")}
              >
                <option value="exact">个人中心的精确数值</option>
                <option value="minimum">只知道至少有这些积分</option>
              </select>
            </label>
            <button type="button" disabled={saving} onClick={save}>
              {saving ? "保存中…" : "保存积分"}
            </button>
          </div>
        )}
        {message && <small role="status">{message}</small>}
      </div>
      <div>
        <strong>接口访问权限</strong>
        <p>
          {profile.apis?.length || 0} 个接口已实测。其他接口可在下载时核验。
        </p>
        <small>
          常规请求上限每分钟 {profile.limits.rpm} 次；具体接口按官方限额降速。
        </small>
        {(account.reported_points != null ||
          account.reported_floor != null) && (
          <small>
            {account.special_terms}{" "}
            <a href={account.rules_url} target="_blank" rel="noreferrer">
              积分与频次说明 ↗
            </a>
          </small>
        )}
        {(account.verified_capabilities || []).map((p) => (
          <small key={p.api}>
            已验证可读取{p.title}（该接口门槛 {num(p.minimum_points)} 分）。
          </small>
        ))}
      </div>
    </div>
  );
}

function grant(entry, profile) {
  if (profile?.denied_apis?.includes(entry.api)) return "已拒绝";
  if (profile?.apis?.includes(entry.api)) return "已实测";
  if (entry.separate_permission) return "独立权限待核验";
  const points =
    profile?.reported_points ??
    Math.max(profile?.reported_floor || 0, profile?.verified_floor || 0);
  if (
    entry.minimum_points != null &&
    points != null &&
    points >= entry.minimum_points
  )
    return "符合文档门槛，下载时核验";
  return "下载时核验";
}

function canSelect(entry, profile) {
  return entry.mode !== "unavailable" && grant(entry, profile) !== "已拒绝";
}

function Entry({ entry, config, change, profile, disabled }) {
  const [open, setOpen] = useState(false),
    [filter, setFilter] = useState("");
  const fields = entry.outputs || [],
    names = fields.map((f) => f.name),
    selected = config?.fields ?? names;
  const available = canSelect(entry, profile);
  const editable = available && !disabled && !!config;
  const key = entry.id;
  const label = grant(entry, profile);
  const toggleField = (name) => {
    const updated = selected.includes(name)
      ? selected.filter((n) => n !== name)
      : [...selected, name];
    change(key, {
      ...config,
      fields: updated.length === names.length ? null : updated,
    });
  };
  const fieldList = fields.filter((f) =>
    (f.name + " " + f.description).toLowerCase().includes(filter.toLowerCase()),
  );
  return (
    <div className="ts-entry">
      <div className="ts-entry-line">
        <label>
          <input
            type="checkbox"
            aria-label={"选择" + entry.title + "（" + entry.api + "）"}
            checked={!!config}
            disabled={disabled || !available}
            onChange={() =>
              change(key, config ? null : { fields: null, params: {} })
            }
          />
          <span>
            <strong>{entry.title}</strong>
            <small>
              {entry.api || "官方工具"} · {entry.category || entry.product}
            </small>
          </span>
        </label>
        <span className="ts-grant">
          {available
            ? label
            : entry.mode === "unavailable"
              ? entry.query_mode === "write"
                ? "账户操作"
                : entry.transport === "sdk"
                  ? "Python SDK"
                  : "官方文件"
              : label}
        </span>
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          {open
            ? "收起"
            : fields.length
              ? fields.length + " 个字段 / 参数"
              : "查看使用说明"}
        </button>
      </div>
      {open && (
        <div className="ts-entry-detail">
          <p>{entry.description}</p>
          <p>
            {entry.hint}{" "}
            <a href={entry.url} target="_blank" rel="noreferrer">
              官方说明 ↗
            </a>
          </p>
          {entry.access && <small>{entry.access}</small>}
          {entry.limits && entry.limits !== entry.access && (
            <small>{entry.limits}</small>
          )}
          {entry.field_note && (
            <small>
              {typeof entry.field_note === "string" ? entry.field_note : null}
            </small>
          )}
          {fields.length > 0 && (
            <>
              {editable &&
                names.includes("ts_code") &&
                !selected.includes("ts_code") && (
                  <small>
                    保存的明细将省略证券代码。如需逐行辨认股票，请勾选 ts_code。
                  </small>
                )}
              <div className="ts-tools">
                <label>
                  查找输出字段
                  <input
                    type="search"
                    value={filter}
                    placeholder="字段名或中文说明"
                    onChange={(e) => setFilter(e.target.value)}
                  />
                </label>
                {editable && (
                  <>
                    <button
                      type="button"
                      disabled={!fieldList.length}
                      onClick={() =>
                        change(key, {
                          ...config,
                          fields:
                            fieldList.length === names.length
                              ? null
                              : fieldList.map((f) => f.name),
                        })
                      }
                    >
                      {filter
                        ? `只选匹配的 ${fieldList.length} 个字段`
                        : "全选字段"}
                    </button>
                    <button
                      type="button"
                      onClick={() => change(key, { ...config, fields: [] })}
                    >
                      清空字段
                    </button>
                  </>
                )}
              </div>
              <div className="ts-field-list">
                {fieldList.map((f) => (
                  <label key={f.name}>
                    <input
                      type="checkbox"
                      disabled={!editable}
                      checked={!!config && selected.includes(f.name)}
                      onChange={() => toggleField(f.name)}
                    />
                    <span>
                      <b>{f.description || f.name}</b>
                      <small>
                        {f.name} · {f.type}
                      </small>
                    </span>
                  </label>
                ))}
              </div>
            </>
          )}
          {entry.inputs?.length > 0 && (
            <details open={entry.mode === "custom" || undefined}>
              <summary>
                查询条件{entry.mode === "custom" ? "（请按接口要求填写）" : ""}
              </summary>
              <div className="ts-params">
                {entry.inputs
                  .filter(
                    (f) => !["limit", "offset", "fields"].includes(f.name),
                  )
                  .map((f) => (
                    <label key={f.name}>
                      {f.name}
                      {entry.required_inputs?.includes(f.name)
                        ? " · 需填写"
                        : f.required && entry.mode === "auto"
                          ? " · 自动安排"
                          : ""}
                      <small>{f.description}</small>
                      <input
                        type="text"
                        disabled={!editable}
                        value={config?.params?.[f.name] ?? ""}
                        placeholder={
                          entry.mode === "auto"
                            ? "按市场和日期自动安排"
                            : "依官方说明填写"
                        }
                        onChange={(ev) =>
                          change(key, {
                            ...config,
                            params: {
                              ...config.params,
                              [f.name]: ev.target.value,
                            },
                          })
                        }
                      />
                    </label>
                  ))}
              </div>
            </details>
          )}
        </div>
      )}
    </div>
  );
}

const PAGE = 12;
export function TushareSelection({ profile, data, locked, busy, onStart }) {
  const [catalog, setCatalog] = useState(null),
    [problem, setProblem] = useState(""),
    [retry, setRetry] = useState(0);
  const storageKey =
    "tushare-selection-v2/" + (profile?.selection_key || "guest");
  const [previous] = useState(() => {
    try {
      return JSON.parse(localStorage.getItem(storageKey)) || {};
    } catch {
      return {};
    }
  });
  const [purpose, setPurpose] = useState(previous.purpose || "catalog"),
    [markets, setMarkets] = useState(previous.markets || allMarkets);
  const [range, setRange] = useState(
    previous.range || { start: data.start, end: data.end },
  );
  const [draft, setDraft] = useState(previous.draft ?? null),
    [q, setQuery] = useState(previous.q ?? ""),
    [product, setProduct] = useState(previous.product ?? "");
  const [only, setOnly] = useState(false),
    [page, setPage] = useState(0),
    [roster, setRoster] = useState(null),
    [requested, setRequested] = useState("");
  useEffect(() => {
    try {
      localStorage.setItem(
        storageKey,
        JSON.stringify({ purpose, markets, range, product, q, draft }),
      );
    } catch {}
  }, [purpose, markets, range, product, q, draft, storageKey]);
  const rosterKey = JSON.stringify([markets, range]);
  const inFlight = useRef(null);
  useEffect(() => {
    let live = true;
    setProblem("");
    api("/tushare-pull/catalog")
      .then((x) => {
        if (live) setCatalog(x);
      })
      .catch((e) => {
        if (live) setProblem(e.message);
      });
    return () => {
      live = false;
    };
  }, [retry]);
  const entries = useMemo(() => catalog?.entries || [], [catalog]);
  const productEntries = useMemo(
    () => (product ? entries.filter((e) => e.product === product) : entries),
    [entries, product],
  );
  const defaults = useMemo(
    () =>
      Object.fromEntries(
        entries
          .filter(
            (e) =>
              e.mode === "auto" &&
              profile &&
              (grant(e, profile) === "已实测" ||
                grant(e, profile).startsWith("符合")),
          )
          .map((e) => [e.id, { fields: null, params: {} }]),
      ),
    [entries, profile],
  );
  const selection = useMemo(() => {
    const requested = draft ?? defaults;
    return Object.fromEntries(
      productEntries
        .filter((e) => requested[e.id] && canSelect(e, profile))
        .map((e) => [e.id, requested[e.id]]),
    );
  }, [productEntries, draft, defaults, profile]);
  function change(k, v) {
    setDraft((old) => {
      const next = { ...(old ?? defaults) };
      if (v) next[k] = v;
      else delete next[k];
      return next;
    });
  }
  const filtered = useMemo(() => {
    const term = q.trim().toLowerCase();
    return productEntries.filter(
      (e) =>
        (!only || !!selection[e.id]) &&
        (!term ||
          [
            e.title,
            e.api,
            e.category,
            e.product,
            ...e.outputs.map((f) => f.name + " " + f.description),
          ]
            .join(" ")
            .toLowerCase()
            .includes(term)),
    );
  }, [productEntries, q, only, selection]);
  const effectivePage = Math.min(
    page,
    Math.max(0, Math.ceil(filtered.length / PAGE) - 1),
  );
  const rows = filtered.slice(effectivePage * PAGE, (effectivePage + 1) * PAGE);
  const enabled = filtered.filter((e) => canSelect(e, profile));
  const checkedMatches = enabled.filter((e) => selection[e.id]).length;
  const ids = Object.keys(selection);
  const marketNeeded =
    purpose === "panel" ||
    productEntries.some((e) => selection[e.id] && e.market_applies);
  const invalidFields = ids.find((id) => selection[id].fields?.length === 0);
  const incomplete = productEntries.filter((e) => {
    const config = selection[e.id];
    if (!config) return false;
    const params = config.params || {};
    return (
      e.required_inputs?.some((k) => !String(params[k] ?? "").trim()) ||
      (e.requires_filter &&
        !Object.values(params).some((v) => String(v).trim()))
    );
  });
  const incompleteIds = new Set(incomplete.map((e) => e.id));
  const readyIds = ids.filter(
    (id) => !incompleteIds.has(id) && selection[id].fields?.length !== 0,
  );
  function showIncomplete() {
    setQuery(incomplete[0].api);
    setOnly(true);
    setPage(0);
  }
  const invalidDates =
    !range.start ||
    !range.end ||
    range.end < range.start ||
    range.end > data.end;
  async function preview() {
    const key = rosterKey;
    inFlight.current = key;
    setRequested(key);
    try {
      const result = await api("/tushare-pull/roster", { markets, ...range });
      if (inFlight.current === key) setRoster({ key, ...result });
    } catch (e) {
      if (inFlight.current === key) setRoster({ key, error: e.message });
    } finally {
      if (inFlight.current === key) setRequested("");
    }
  }
  const savedRoster = data.roster_preview;
  const matchingRoster =
    roster?.key === rosterKey
      ? roster
      : savedRoster &&
          savedRoster.start === range.start &&
          savedRoster.end === range.end &&
          savedRoster.markets.length === markets.length &&
          markets.every((m) => savedRoster.markets.includes(m))
        ? savedRoster
        : null;
  function submit() {
    onStart({
      purpose,
      markets,
      ...range,
      selections:
        purpose === "catalog"
          ? ids.map((id) => ({
              id,
              fields: selection[id].fields,
              params: Object.fromEntries(
                Object.entries(selection[id].params).filter(
                  ([, v]) => v !== "",
                ),
              ),
            }))
          : [],
    });
  }
  if (!catalog)
    return (
      <p role="status">
        {problem ? (
          <>
            {problem}{" "}
            <button onClick={() => setRetry((n) => n + 1)}>重新读取目录</button>
          </>
        ) : (
          "正在读取官方接口与字段目录…"
        )}
      </p>
    );
  return (
    <div className="ts-chooser">
      <h3>同步到本机</h3>
      <div className="ts-purpose" role="group" aria-label="下载用途">
        {[
          ["catalog", "自选数据与字段"],
          ["panel", "生成回测用日线版本"],
        ].map(([id, label]) => (
          <button
            type="button"
            key={id}
            aria-pressed={id === purpose}
            disabled={locked}
            onClick={() => setPurpose(id)}
          >
            {label}
          </button>
        ))}
      </div>
      <fieldset disabled={locked}>
        <legend>A 股市场范围</legend>
        <div className="ts-markets">
          {Object.entries(catalog.markets).map(([key, name]) => (
            <label key={key}>
              <input
                type="checkbox"
                checked={markets.includes(key)}
                onChange={() =>
                  setMarkets((m) =>
                    m.includes(key) ? m.filter((x) => x !== key) : [...m, key],
                  )
                }
              />
              {name}
            </label>
          ))}
        </div>
        <small>
          按官方证券名录选择区间内上市、暂停上市和退市的 A
          股。其他品种按各自接口条件下载。
        </small>
      </fieldset>
      <div className="ts-dates">
        <label>
          开始日期
          <input
            type="date"
            value={range.start}
            max={range.end}
            disabled={locked}
            onChange={(e) => setRange({ ...range, start: e.target.value })}
          />
        </label>
        <label>
          结束日期
          <input
            type="date"
            value={range.end}
            min={range.start}
            max={data.end}
            disabled={locked}
            onChange={(e) => setRange({ ...range, end: e.target.value })}
          />
        </label>
      </div>
      <div className="ts-roster">
        <button
          type="button"
          disabled={
            !profile || locked || !markets.length || invalidDates || !!requested
          }
          onClick={preview}
        >
          {requested ? "正在读取证券名录…" : "查看所选市场的股票数量"}
        </button>
        {matchingRoster ? (
          <span role="status">
            {matchingRoster.error ||
              "区间内合计 " +
                num(matchingRoster.total) +
                " 只 · " +
                Object.entries(matchingRoster.counts)
                  .map(([k, n]) => catalog.markets[k] + " " + num(n))
                  .join(" / ") +
                " · 名录读取于 " +
                new Date(matchingRoster.as_of).toLocaleDateString("zh-CN")}
          </span>
        ) : (
          <small>下载开始时会固定本次股票名单。</small>
        )}
      </div>
      {purpose === "catalog" ? (
        <>
          <div className="ts-directory-title">
            <h3>数据接口与字段</h3>
            <small>
              官方目录 · {entries.length} 项 · {catalog.as_of}
            </small>
          </div>
          <div className="ts-tools">
            <label>
              搜索接口或字段
              <input
                type="search"
                placeholder="例如 每股收益、daily、收盘价"
                value={q}
                onChange={(e) => {
                  setQuery(e.target.value);
                  setPage(0);
                }}
              />
            </label>
            <label>
              产品分类
              <select
                value={product}
                disabled={locked}
                onChange={(e) => {
                  setProduct(e.target.value);
                  setPage(0);
                }}
              >
                <option value="">全部产品</option>
                {[...new Set(entries.map((e) => e.product))].map((p) => (
                  <option key={p}>{p}</option>
                ))}
              </select>
            </label>
          </div>
          <div className="ts-tools">
            <span aria-live="polite">
              找到 {filtered.length} 项 · 可选 {enabled.length} 项 · 已勾选{" "}
              {checkedMatches} 项
              {checkedMatches !== ids.length &&
                ` · 本次下载共 ${ids.length} 项`}
            </span>
            <label className="ts-check">
              <input
                type="checkbox"
                checked={only}
                onChange={(e) => {
                  setOnly(e.target.checked);
                  setPage(0);
                }}
              />
              只看已选
            </label>
            <button
              disabled={locked || !enabled.length}
              onClick={() =>
                setDraft(
                  Object.fromEntries(
                    enabled.map((e) => [
                      e.id,
                      selection[e.id] ?? { fields: null, params: {} },
                    ]),
                  ),
                )
              }
            >
              全选当前结果
            </button>
            <button
              disabled={locked || !ids.length}
              onClick={() => setDraft({})}
            >
              清空下载清单
            </button>
            <button
              disabled={locked}
              onClick={() =>
                setDraft(
                  product
                    ? Object.fromEntries(
                        productEntries
                          .filter((e) => defaults[e.id])
                          .map((e) => [e.id, defaults[e.id]]),
                      )
                    : null,
                )
              }
            >
              恢复默认选择
            </button>
          </div>
          <small>
            本次下载限于「{product || "全部产品"}
            」中勾选的接口。全选会用所有分页的匹配项替换下载清单。
          </small>
          <div className="ts-directory">
            {rows.map((e) => (
              <Entry
                key={e.id}
                entry={e}
                config={selection[e.id]}
                change={change}
                profile={profile}
                disabled={locked}
              />
            ))}
            {!rows.length && <p>没有匹配的数据，可更换关键词或产品分类。</p>}
          </div>
          {filtered.length > PAGE && (
            <div className="ts-pager">
              <button
                disabled={!effectivePage}
                onClick={() => setPage(effectivePage - 1)}
              >
                上一页
              </button>
              <span>
                第 {effectivePage + 1} / {Math.ceil(filtered.length / PAGE)} 页
              </span>
              <button
                disabled={(effectivePage + 1) * PAGE >= filtered.length}
                onClick={() => setPage(effectivePage + 1)}
              >
                下一页
              </button>
            </div>
          )}
        </>
      ) : (
        <div className="ts-panel-help">
          <strong>生成研究中可选择的行情版本</strong>
          <p>
            按所选市场下载日线、复权、估值、证券名录、指数和财务等回测必需资料，并核验版本。
          </p>
          {markets.includes("bj") && (
            <p>
              现有回测规则覆盖沪深四个板块。生成研究版请取消北交所；北交所行情可在「自选数据与字段」中完整下载。
            </p>
          )}
        </div>
      )}
      {purpose === "catalog" && incomplete.length > 0 && (
        <div className="ts-roster" role="status">
          <span>
            {incomplete.length} 个已选接口还需要查询条件，首项为「
            {incomplete[0].title}」。
          </span>
          <button type="button" onClick={showIncomplete}>
            查看待填写的接口
          </button>
          {readyIds.length > 0 && (
            <button
              type="button"
              disabled={locked}
              onClick={() =>
                setDraft(
                  Object.fromEntries(readyIds.map((id) => [id, selection[id]])),
                )
              }
            >
              仅保留条件已齐的 {readyIds.length} 项
            </button>
          )}
        </div>
      )}
      <div className="ts-submit">
        <button
          type="button"
          className="button primary"
          onClick={submit}
          disabled={
            locked ||
            busy ||
            !profile ||
            invalidDates ||
            (marketNeeded && !markets.length) ||
            (purpose === "catalog"
              ? !ids.length || !!invalidFields || !!incomplete.length
              : markets.includes("bj") || !markets.length)
          }
        >
          {busy === "start"
            ? "正在登记…"
            : purpose === "panel"
              ? "开始下载并生成研究版"
              : "开始下载所选数据"}
        </button>
        <small>
          {!profile
            ? "先在上方校验 Token 即可开始。"
            : purpose === "catalog" && invalidFields
              ? "有接口尚未选择输出字段。"
              : invalidDates
                ? "请检查起止日期。"
                : purpose === "catalog"
                  ? `本次下载 · ${product || "全部产品"} · ${ids.length} 项，按所选字段保存到本机。`
                  : ""}
        </small>
      </div>
    </div>
  );
}
