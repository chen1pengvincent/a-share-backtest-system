"""Bounded read-only queries to the publicly documented CNINFO page endpoints.

Endpoint names and parameters come from archived history-notice.js. No login,
fingerprint generation, challenge handling, keys, paid API or automatic retry.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "evidence/real-pilot-20261011/public-announcement-catalogue"
MAX_REQUESTS = 11


def main():
    OUTPUT.mkdir(exist_ok=True)
    if list(OUTPUT.iterdir()):
        raise RuntimeError("PUBLIC_CATALOGUE_ALREADY_ATTEMPTED_NO_AUTOMATIC_RETRY")
    count = 0
    records, entries = [], []
    outcome = {"schema_version": "lqw-public-catalogue-check-v1", "status": "blocked",
               "historical_known_at_granted": False, "human_review_created": False,
               "paid_calls": 0, "request_cap": MAX_REQUESTS}
    with httpx.Client(verify=True, trust_env=False, follow_redirects=False, timeout=20,
                      headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search"}) as client:
        def query(route, payload):
            nonlocal count
            count += 1
            if count > MAX_REQUESTS:
                raise ValueError("PUBLIC_CATALOGUE_LIMIT")
            if count > 1:
                time.sleep(1.25)
            request = {"url": "https://www.cninfo.com.cn/new/" + route,
                       "method": "POST_read_only_query", "form": payload,
                       "requested_at": datetime.now(timezone.utc).isoformat()}
            (OUTPUT / f"request-{count:02}.json").write_text(json.dumps(request, ensure_ascii=False, indent=2))
            response = client.post(request["url"], data=payload)
            raw = response.content
            (OUTPUT / f"response-{count:02}.bin").write_bytes(raw)
            record = {"request": count, "http_status": response.status_code,
                      "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
            records.append(record)
            if response.status_code != 200 or len(raw) > 4 * 1024**2:
                raise ValueError("PUBLIC_CATALOGUE_HTTP_OR_SIZE")
            return response.json()
        try:
            matches = query("information/topSearch/query", {"keyWord": "000001", "maxNum": 10, "plate": "szsh"})
            selected = [row for row in matches if row.get("code") == "000001" and row.get("zwjc") == "平安银行"]
            if len(selected) != 1 or not selected[0].get("orgId"):
                raise ValueError("PUBLIC_CATALOGUE_IDENTITY")
            key = selected[0]["orgId"]
            total = None
            for page in range(1, 11):
                result = query("hisAnnouncement/query", {"pageNum": page, "pageSize": 30,
                    "column": "szse", "tabName": "fulltext", "plate": "", "stock": "000001," + key,
                    "searchkey": "", "secid": "", "category": "", "trade": "",
                    "seDate": "2024-11-01~2025-12-31", "sortName": "", "sortType": "", "isHLtitle": "true"})
                announced = result.get("totalAnnouncement")
                if type(announced) is not int or (total is not None and announced != total):
                    raise ValueError("PUBLIC_CATALOGUE_TOTAL_CHANGED")
                total = announced
                rows = result.get("announcements")
                if not isinstance(rows, list) or any(row.get("secCode") != "000001" for row in rows):
                    raise ValueError("PUBLIC_CATALOGUE_ROWS")
                entries.extend(rows)
                if not result.get("hasMore") or len(entries) >= total:
                    break
            ids = [row.get("announcementId") for row in entries]
            if len(ids) != len(set(ids)) or len(entries) != total or any(x is None for x in ids):
                raise ValueError("PUBLIC_CATALOGUE_COVERAGE")
            outcome.update(status="current_catalogue_pagination_complete_unreviewed", total=total,
                           org_id=key, entries=entries,
                           limitation="当前目录分页完整不等于历史版本完整；公告时间字段不直接授予known_at；目录标题不能替代每份正文。")
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            outcome.update(status="blocked", error_type=type(exc).__name__,
                           error_code=str(exc) if type(exc) is ValueError and str(exc).startswith("PUBLIC_") else "PUBLIC_CATALOGUE_UNAVAILABLE")
    outcome.update(requests=count, receipts=records, finished_at=datetime.now(timezone.utc).isoformat())
    (OUTPUT / "report.json").write_text(json.dumps(outcome, ensure_ascii=False, indent=2))
    print(json.dumps({k: outcome.get(k) for k in ("status", "requests", "total", "error_code")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
