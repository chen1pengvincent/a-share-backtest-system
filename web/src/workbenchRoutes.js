export const workPages = [
  ["home", "首页", "overview"],
  ["picks", "每日策略选股", "candles"],
  ["assets", "我的研究", "layers"],
  ["runs", "运行与结果", "chart"],
  ["accounts", "每日计划与账户", "calendar"],
  ["data", "数据与任务", "database"],
  ["settings", "设置", "settings"],
];
const owners = {
  strategies: "assets",
  macro: "assets",
  research: "runs",
  backtest: "runs",
  results: "runs",
  "daily-backtests": "runs",
  history: "runs",
  archive: "runs",
  daily: "accounts",
  sources: "data",
};
export function ownerOf(route) {
  if (route.page === "v04")
    return (
      {
        daily: "accounts",
        reports: "runs",
        research: "runs",
        macro: "assets",
        strategies: "assets",
      }[route.tab] || "assets"
    );
  return owners[route.page] || route.page;
}
export function readRoute(search = window.location.search) {
  const params = Object.fromEntries(new URLSearchParams(search));
  const allowed = [
    ...workPages.map((p) => p[0]),
    ...Object.keys(owners),
    "v04",
  ];
  return allowed.includes(params.page) ? params : { page: "home" };
}

export function openRecord(item, go, compare) {
  if (item.source === "daily")
    go("daily-backtests", { id: item.id, ...(compare ? { compare } : {}) });
  if (item.source === "research")
    go("runs", {
      type: item.type,
      record: item.id,
      ...(compare ? { compare } : {}),
    });
  if (item.source === "v04") go("v04", { tab: "reports", id: item.id });
  if (item.source === "snapshot") go("results", { id: item.id });
  if (item.source === "archive") go("archive", { id: item.id });
}
