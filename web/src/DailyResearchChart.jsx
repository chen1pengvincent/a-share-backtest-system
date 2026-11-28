import React, { useEffect, useMemo, useState } from "react";
import { api } from "./api.js";
import { PriceTrace } from "./V04Reports.jsx";

export function DailyResearchChart({run, selected, onSelect, focusDay, onDate}) {
  const [securities, setSecurities] = useState([]), [error, setError] = useState("");
  const [localSelected, setLocalSelected] = useState("");
  useEffect(() => {
    let current = true;
    setSecurities([]); setError("");
    api(`/daily-backtests/${run.id}/chart-securities`).then(value => {if (current) setSecurities(value.securities);})
      .catch(reason => {if (current) setError(reason.message);});
    return () => {current = false;};
  }, [run.id]);
  const result = useMemo(() => ({security_ids: securities.map(s => s.security_id)}), [securities]);
  return <section className="daily-research-chart">
    {error && <p role="alert">{error}</p>}
    {!error && !securities.length && <p>正在读取当次行情目录…</p>}
    {securities.length > 0 && <PriceTrace report={{id:run.id,kind:"daily_research"}} result={result}
      selected={selected ?? localSelected} onSelect={onSelect || setLocalSelected}
      chartBase={`/daily-backtests/${run.id}`} focusDay={focusDay} onDate={onDate} />}
  </section>;
}

export function DailyFactorTrace({run}) {
  const [opened, setOpened] = useState(false);
  return <details onToggle={event => {if(event.target === event.currentTarget) setOpened(event.currentTarget.open);}}>
    <summary>查看股票行情与当次因子原值</summary>
    {opened && <DailyResearchChart run={run} focusDay={run.start} />}
  </details>;
}
