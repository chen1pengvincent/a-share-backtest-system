import React, { useEffect, useState } from "react";
import { api } from "./api.js";

export function useRead(path, revision = 0) {
  const [result, setResult] = useState(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!path) return;
    let current = true;
    const set = (fields) => {
      if (current) setResult({ path, revision, attempt, ...fields });
    };
    api(path)
      .then((value) => set({ value }))
      .catch((error) => set({ error: error.message }));
    return () => {
      current = false;
    };
  }, [path, revision, attempt]);
  const visible =
    result &&
    result.path === path &&
    result.revision === revision &&
    result.attempt === attempt;
  return {
    ...(visible ? result : {}),
    retry: () => setAttempt((value) => value + 1),
  };
}

export function Pending({ result }) {
  if (result.error)
    return (
      <p className="message error" role="alert">
        {result.error}{" "}
        <button type="button" onClick={result.retry}>
          重新读取
        </button>
      </p>
    );
  return (
    <p className="muted" role="status">
      正在读取工作区…
    </p>
  );
}
