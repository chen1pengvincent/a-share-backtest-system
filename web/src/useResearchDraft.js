import { useEffect, useRef, useState } from "react";
import { api } from "./api.js";

// In-flight writes are serialized. A conflicting editor keeps its own server copy.
export function useResearchDraft(assetType, initialId) {
  const session = useRef(null);
  if (!session.current)
    session.current = {
      id: initialId || crypto.randomUUID(),
      revision: 0,
      timer: null,
      inflight: null,
      pending: null,
    };
  const live = useRef(true);
  const [message, setMessage] = useState("");
  const [dirty, setDirty] = useState(false);
  function attach(doc) {
    Object.assign(session.current, { id: doc.id, revision: doc.revision });
    setMessage("已恢复 " + doc.name);
  }
  async function flush() {
    const ctx = session.current;
    clearTimeout(ctx.timer);
    if (ctx.inflight) return ctx.inflight;
    if (!ctx.pending) return true;
    ctx.inflight = (async () => {
      while (ctx.pending) {
        const value = ctx.pending;
        ctx.pending = null;
        try {
          const saved = await api("/research-assets/drafts", {
            ...value,
            asset_type: assetType,
            draft_id: ctx.id,
            revision: ctx.revision,
          });
          ctx.id = saved.id;
          ctx.revision = saved.revision;
          if (live.current) {
            const current = new URL(window.location.href);
            const isEditor =
              assetType === "run"
                ? current.searchParams.get("page") === "runs" &&
                  !current.searchParams.has("record")
                : current.searchParams.get("page") === "v04" &&
                  current.searchParams.get("tab") === "macro";
            if (isEditor && current.searchParams.get("draft") !== saved.id) {
              current.searchParams.set("draft", saved.id);
              history.replaceState(history.state, "", current);
            }
            setDirty(!!ctx.pending);
            setMessage(
              saved.conflict
                ? "原草稿已在另一页更改，本次输入已另存副本。"
                : "草稿已保存 · " +
                    new Date(saved.updated_at).toLocaleTimeString("zh-CN", {
                      hour: "2-digit",
                      minute: "2-digit",
                    }),
            );
          }
        } catch (error) {
          ctx.pending ||= value;
          if (live.current) setMessage("草稿尚未保存 · " + error.message);
          break;
        }
      }
      return !ctx.pending;
    })().finally(() => {
      ctx.inflight = null;
    });
    return ctx.inflight;
  }
  function stage(editor, name, baseId) {
    const ctx = session.current;
    ctx.pending = { editor, name, base_id: baseId || null };
    clearTimeout(ctx.timer);
    setDirty(true);
    setMessage("正在保存草稿…");
    ctx.timer = setTimeout(flush, 200);
  }
  useEffect(() => {
    live.current = true;
    const leave = (event) => {
      if (session.current.pending || session.current.inflight) {
        flush();
        event.preventDefault();
        event.returnValue = "";
      }
    };
    const hidden = () => {
      if (document.visibilityState === "hidden") flush();
    };
    const navigate = async (event) => {
      const ctx = session.current;
      if (!ctx.pending && !ctx.inflight) return;
      event.preventDefault();
      await flush();
      if (!ctx.pending && !ctx.inflight) event.detail.resume();
      else event.detail.cancel?.();
    };
    window.addEventListener("workbench-before-navigate", navigate);
    window.addEventListener("beforeunload", leave);
    document.addEventListener("visibilitychange", hidden);
    return () => {
      window.removeEventListener("workbench-before-navigate", navigate);
      window.removeEventListener("beforeunload", leave);
      document.removeEventListener("visibilitychange", hidden);
      live.current = false;
      flush();
    };
  }, []);
  return {
    stage,
    flush,
    attach,
    getId: () => session.current.id,
    dirty,
    message,
  };
}
