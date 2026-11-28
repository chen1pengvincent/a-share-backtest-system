import React, {
  createContext,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import {
  glossary,
  termsById,
  resolveTerm,
  describeFields,
  pageTopics,
} from "./glossary.js";

const GlossaryContext = createContext(null);
const focusable =
  'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex="0"]';

export function GlossaryProvider({ children }) {
  const [dialog, setDialog] = useState(null);
  const [search, setSearch] = useState("");
  const panel = useRef(null);
  const restore = useRef(null);
  const open = (next, trigger) => {
    if (!dialog) restore.current = trigger || document.activeElement;
    setSearch("");
    setDialog(next);
  };
  const close = () => {
    setDialog(null);
    requestAnimationFrame(() => {
      if (restore.current?.isConnected) restore.current.focus();
    });
  };
  useEffect(() => {
    if (!dialog) return;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    panel.current?.querySelector(focusable)?.focus();
    const handleKey = (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        close();
      }
      if (event.key !== "Tab" || !panel.current) return;
      const items = [...panel.current.querySelectorAll(focusable)].filter(
        (el) => !el.hidden && el.getClientRects().length,
      );
      const first = items[0];
      const last = items.at(-1);
      if (!first) {
        event.preventDefault();
        panel.current.focus();
        return;
      }
      if (
        event.shiftKey &&
        (document.activeElement === first ||
          !panel.current.contains(document.activeElement))
      ) {
        event.preventDefault();
        last.focus();
      }
      if (
        !event.shiftKey &&
        (document.activeElement === last ||
          !panel.current.contains(document.activeElement))
      ) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", handleKey, true);
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener("keydown", handleKey, true);
    };
  }, [dialog?.type, dialog?.id]);
  const title =
    dialog?.type === "term"
      ? termsById[dialog.id]?.title
      : dialog?.type === "fields"
        ? "原始字段解释"
        : "离线术语表";
  const matching = glossary.filter(
    (term) =>
      !search.trim() ||
      [term.title, term.summary, term.id, ...term.aliases, ...term.keys]
        .join(" ")
        .toLocaleLowerCase()
        .includes(search.trim().toLocaleLowerCase()),
  );
  return (
    <GlossaryContext.Provider value={{ open, close }}>
      {children}
      {dialog &&
        createPortal(
          <div
            className="glossary-shade"
            onMouseDown={(event) => {
              if (event.target === event.currentTarget) close();
            }}
          >
            <section
              className="glossary-dialog"
              role="dialog"
              aria-modal="true"
              aria-labelledby="glossary-dialog-title"
              ref={panel}
              tabIndex={-1}
            >
              <header className="glossary-dialog-head">
                <div>
                  <span className="eyebrow">本机内置 · 不调用 AI</span>
                  <h2 id="glossary-dialog-title">{title}</h2>
                </div>
                <button
                  type="button"
                  className="button secondary"
                  onClick={close}
                  aria-label="关闭术语解释"
                >
                  关闭
                </button>
              </header>
              {dialog.type === "term" && (
                <TermArticle term={termsById[dialog.id]} />
              )}
              {dialog.type === "index" && (
                <>
                  <label className="glossary-search">
                    搜索名称或字段
                    <input
                      type="search"
                      value={search}
                      onChange={(event) => setSearch(event.target.value)}
                      placeholder="例如：滑点、p_value、任务完成"
                    />
                  </label>
                  <p className="muted small">
                    {matching.length}{" "}
                    个词条。解释随本机版本打包；未知字段不猜测，不改变输入或统计结果。
                  </p>
                  <div className="glossary-list">
                    {matching.map((term) => (
                      <button
                        type="button"
                        className="glossary-entry"
                        key={term.id}
                        onClick={() => setDialog({ type: "term", id: term.id })}
                      >
                        <strong>{term.title}</strong>
                        <span>{term.summary}</span>
                      </button>
                    ))}
                  </div>
                  {!matching.length && (
                    <p>
                      没有已收录的解释。请保留原字段名和记录，不要据此自行推断含义。
                    </p>
                  )}
                </>
              )}
              {dialog.type === "fields" && (
                <FieldDescriptions
                  value={dialog.value}
                  fieldContext={dialog.fieldContext}
                />
              )}
              {dialog.type !== "index" && (
                <button
                  type="button"
                  className="button text"
                  onClick={() => {
                    setSearch("");
                    setDialog({ type: "index" });
                  }}
                >
                  浏览全部术语
                </button>
              )}
            </section>
          </div>,
          document.body,
        )}
    </GlossaryContext.Provider>
  );
}

function TermArticle({ term }) {
  if (!term) return <p>该字段尚未收录，原名与原值保持不变。</p>;
  return (
    <article className="term-article">
      <p className="term-summary">{term.summary}</p>
      <dl>
        <div>
          <dt>本软件怎样使用</dt>
          <dd>{term.detail}</dd>
        </div>
        <div>
          <dt>单位与范围</dt>
          <dd>{term.unit}</dd>
        </div>
        {term.example && (
          <div>
            <dt>简单例子</dt>
            <dd>{term.example}</dd>
          </div>
        )}
        <div>
          <dt>容易误解的地方</dt>
          <dd>{term.caution}</dd>
        </div>
        <div>
          <dt>定义依据</dt>
          <dd className="term-source">{term.source}</dd>
        </div>
      </dl>
    </article>
  );
}

export function TermHelp({ termId, label }) {
  const context = useContext(GlossaryContext);
  const term = termsById[termId || resolveTerm(label)];
  const [shown, setShown] = useState(false);
  const [position, setPosition] = useState(null);
  const trigger = useRef(null);
  const popup = useRef(null);
  const timer = useRef(null);
  const tooltipId = useId();
  const show = () => {
    clearTimeout(timer.current);
    setShown(true);
  };
  const hideSoon = () => {
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setShown(false), 180);
  };
  useEffect(() => () => clearTimeout(timer.current), []);
  useEffect(() => {
    if (!shown) return;
    const dismiss = (event) => {
      if (event.key === "Escape") setShown(false);
    };
    document.addEventListener("keydown", dismiss);
    return () => document.removeEventListener("keydown", dismiss);
  }, [shown]);
  useLayoutEffect(() => {
    if (!shown || !trigger.current || !term) return;
    const reposition = () => {
      const rect = trigger.current.getBoundingClientRect();
      if (rect.bottom <= 0 || rect.top >= window.innerHeight) {
        setShown(false);
        return;
      }
      const width = Math.min(330, window.innerWidth - 24);
      const height = popup.current?.getBoundingClientRect().height || 112;
      const below = window.innerHeight - rect.bottom > height + 16;
      setPosition({
        left: Math.max(12, Math.min(rect.left, window.innerWidth - width - 12)),
        top: Math.max(12, below ? rect.bottom + 7 : rect.top - height - 7),
        width,
      });
    };
    reposition();
    window.addEventListener("resize", reposition);
    window.addEventListener("scroll", reposition, true);
    return () => {
      window.removeEventListener("resize", reposition);
      window.removeEventListener("scroll", reposition, true);
    };
  }, [shown, term]);
  if (!term || !context) return null;
  return (
    <>
      <button
        ref={trigger}
        type="button"
        className="term-help"
        aria-label={`${label || term.title}：查看解释`}
        aria-describedby={shown ? tooltipId : undefined}
        onMouseEnter={show}
        onMouseLeave={hideSoon}
        onFocus={show}
        onBlur={hideSoon}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            setShown(false);
            event.stopPropagation();
          }
        }}
        onClick={(event) => {
          event.preventDefault();
          event.stopPropagation();
          setShown(false);
          context.open({ type: "term", id: term.id }, event.currentTarget);
        }}
      >
        ?
      </button>
      {shown &&
        createPortal(
          <div
            id={tooltipId}
            ref={popup}
            role="tooltip"
            className="term-tooltip"
            style={position || { visibility: "hidden" }}
            onMouseEnter={show}
            onMouseLeave={hideSoon}
          >
            <strong>{term.title}</strong>
            <p>{term.summary}</p>
            <span>点击问号查看口径、例子和限制；Esc 收起。</span>
          </div>,
          document.body,
        )}
    </>
  );
}

export function TermLabel({ children, termId }) {
  return (
    <span className="term-label">
      {children}
      <TermHelp
        label={typeof children === "string" ? children : undefined}
        termId={termId}
      />
    </span>
  );
}

export function GlossaryButton({ page }) {
  const context = useContext(GlossaryContext);
  return (
    <button
      type="button"
      className="button text glossary-open"
      onClick={(event) =>
        context.open({ type: "index", page }, event.currentTarget)
      }
    >
      术语表
    </button>
  );
}

export function PageTerms({ page }) {
  const topics = pageTopics[page] || [];
  return (
    <details className="page-terms">
      <summary>本页术语与阅读提示（离线可用）</summary>
      <div className="term-chips">
        {topics.map((id) => (
          <TermLabel key={id} termId={id}>
            {termsById[id].title}
          </TermLabel>
        ))}
      </div>
    </details>
  );
}

export function JsonFieldHelp({ value, text, fieldContext }) {
  const context = useContext(GlossaryContext);
  let content = value;
  let invalid = false;
  if (text !== undefined) {
    try {
      content = JSON.parse(text);
    } catch {
      invalid = true;
    }
  }
  return (
    <div className="json-tools">
      <button
        type="button"
        className="button text"
        disabled={invalid}
        onClick={(event) =>
          context.open(
            { type: "fields", value: content, fieldContext },
            event.currentTarget,
          )
        }
      >
        解释这些 JSON 字段
      </button>
      {invalid && <small>先修正 JSON 格式才能列出字段；原输入保持不变。</small>}
    </div>
  );
}

function FieldDescriptions({ value, fieldContext }) {
  const [query, setQuery] = useState("");
  const { fields, truncated } = describeFields(value, 200, fieldContext);
  const list = fields.filter(
    (field) =>
      !query.trim() ||
      `${field.path} ${termsById[field.termId]?.title || "未收录"}`.includes(
        query.trim(),
      ),
  );
  return (
    <>
      <p className="body-copy">
        下列路径对应原始字段，数值、空值和未知字段均保持不变。相同数组结构合并展示；需要查更多内容时仍可复制完整
        JSON。
      </p>
      <label className="glossary-search">
        筛选字段路径
        <input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="例如：metrics、lookback"
        />
      </label>
      <div className="json-field-list">
        {list.map((field) => (
          <div className="json-field-row" key={field.path}>
            <code>{field.path}</code>
            {field.termId ? (
              <div>
                <TermLabel termId={field.termId}>
                  {termsById[field.termId].title}
                </TermLabel>
                <p>{termsById[field.termId].summary}</p>
              </div>
            ) : (
              <span className="unknown-term">
                未收录此字段的定义，请按原始合同核查，不推断含义。
              </span>
            )}
          </div>
        ))}
      </div>
      {truncated && (
        <p className="small muted">
          为保持响应，只展开前 200 个不同字段路径；完整原始内容仍可复制。
        </p>
      )}
      {!fields.length && <p>当前值没有可列出的对象字段。</p>}
    </>
  );
}
