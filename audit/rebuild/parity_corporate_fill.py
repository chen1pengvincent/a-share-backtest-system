"""Fill missing corporate events in rebuild/data_jq (JQ prices) from the Tushare-derived set.

JQ dividend export was truncated at 5000 rows (finance.run_query default limit),
so several ex-date events are absent. Prices/adjustment come from JQ; the event
list for gift shares / cash dividends is completed from rebuild/data2 (Tushare).
Every added event is logged by (security, ex_date) for the audit ledger.
"""
import json, pathlib

ROOT = pathlib.Path(__file__).resolve().parent
src_raw = json.load(open(ROOT / "data2" / "corporate.json"))
src = src_raw["distributions"] if isinstance(src_raw, dict) else src_raw
dst_path = ROOT / "data_jq" / "corporate.json"
dst = json.load(open(dst_path))

meta = json.load(open(ROOT / "data_jq" / "meta.json"))
by_code = {}
for s in meta["securities"]:
    parts = s["security_id"].split("_")
    by_code[parts[3]] = s["security_id"]
sids = set(by_code.values())
have = {(e["security_id"], e["ex_date"]) for e in dst["distributions"]}
added = []
def norm_sid(raw):
    parts = str(raw).split("_")
    code = parts[3] if len(parts) > 3 else ""
    return by_code.get(code)

for e0 in src:
    sid = norm_sid(e0.get("security_id"))
    if sid is None:
        continue
    e = dict(e0)
    e["security_id"] = sid
    ex = str(e.get("ex_date") or "")
    if ex < "2022-01-01" or ex > "2026-10-31":
        continue
    key = (e["security_id"], ex)
    if key in have:
        continue
    ev = dict(e)
    ev["kind"] = ev.get("kind", "distribution")
    ev["event_id"] = ev.get("event_id") or f"ts-fill-{ev['security_id']}-{ex}"
    ev["evidence_kind"] = "latest_series"
    ev["fill_source"] = "tushare_fill"
    dst["distributions"].append(ev)
    added.append(key)

dst["distributions"].sort(key=lambda e: (e["security_id"], e["ex_date"]))
json.dump(dst, open(dst_path, "w"), ensure_ascii=False)
print("existing", len(have), "added", len(added), "total", len(dst["distributions"]))
print("sample", added[:5])
print("688301 2026-06-12 in added:", ("CN_A_SH_688301_20200918", "2026-06-12") in added)
