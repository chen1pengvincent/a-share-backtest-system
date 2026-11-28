"""Bounded, public primary-source archive for the frozen 2025 case.

This saves bytes and failed retrievals. It never assigns historical known_at,
imports an evidence pack, reviews sources, calls a paid API, or runs a strategy.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "evidence/real-pilot-20261011/public-sources"
SOURCES = [
    ("identity-history", "https://bank.pingan.com/aboutpingan/index.shtml", "html", "历史主体选择依据；当前旧过渡网页不代表2025全部身份事实"),
    ("identity-2014-ir", "https://resources.pingan.com/app_upload/file/ir/ae556d97a21d4b9ebea9bbfbf7c02e97.pdf", "pdf", "早期发行人历史里程碑及2012更名、代码关系"),
    ("dividend-2025-june", "https://static.cninfo.com.cn/finalpage/2025-06-05/1223765073.PDF", "pdf", "普通A股每10股3.62元实施公告；不等于客户开盘可用证明"),
    ("dividend-2025-october", "https://static.cninfo.com.cn/finalpage/2025-09-30/1224693497.PDF", "pdf", "普通A股每10股2.36元实施公告；不并入优先股"),
    ("szse-calendar-2024", "https://www.szse.cn/disclosure/notice/t20231226_605108.html", "html", "2024官方休市安排；与交易规则和临时调整核对"),
    ("szse-calendar-2025", "https://www.szse.cn/disclosure/notice/t20241223_611283.html", "html", "2025官方休市安排；与交易规则和临时调整核对"),
    ("sse-calendar-2025", "https://www.sse.com.cn/disclosure/announcement/general/c/c_20241223_10767108.shtml", "html", "2025沪市与指数日历对照"),
    ("szse-trading-rules-2023", "https://docs.static.szse.cn/www/disclosure/notice/general/W020230201595730281095.pdf", "pdf", "2023交易规则原件；核对后续生效及修订情况"),
    ("stamp-tax-2023", "https://m.mof.gov.cn/czxw/202308/t20230827_3904226.htm", "html", "2023年8月28日起印花税减半公告，仍须结合基础税率/卖方义务"),
    ("tushare-daily-contract", "https://tushare.pro/document/2?doc_id=27", "html", "未复权日线、单位、参数及当前更新说明；不证明历史版本"),
    ("tushare-suspend-contract", "https://tushare.pro/document/2?doc_id=214", "html", "停复牌字段及查询参数，空响应不授予完整无事件结论"),
    ("tushare-master-contract", "https://tushare.pro/document/2?doc_id=25", "html", "按代码和全部状态请求主表；不作为历史身份认证"),
    ("tushare-dividend-contract", "https://tushare.pro/document/2?doc_id=103", "html", "分红字段、实施阶段及每股口径"),
    ("chinaclear-settlement-2024", "https://www.chinaclear.cn/zdjs/qsz/202412/0cf5e988eef34388b362ad6ef069319a/files/%E9%99%84%E6%B3%A8%E5%8F%82%E8%80%832%EF%BC%9A%E3%80%8A%E4%B8%AD%E5%9B%BD%E7%BB%93%E7%AE%97%E6%B7%B1%E5%9C%B3%E5%88%86%E5%85%AC%E5%8F%B8%E8%AF%81%E5%88%B8%E8%B5%84%E9%87%91%E7%BB%93%E7%AE%97%E4%B8%9A%E5%8A%A1%E6%8C%87%E5%8D%97%E3%80%8B.pdf", "pdf", "2024年12月23日生效版候选，原件未取得前不得沿用旧版"),
]


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    results = []
    with httpx.Client(verify=True, trust_env=False, follow_redirects=False, timeout=20) as client:
        for identity, url, extension, purpose in SOURCES:
            receipt = OUTPUT / (identity + ".json")
            if receipt.exists():
                saved = json.loads(receipt.read_bytes())
                if saved["url"] != url:
                    raise RuntimeError("SOURCE_PLAN_CHANGED")
                if saved.get("local_path"):
                    raw = (ROOT / saved["local_path"]).read_bytes()
                    if hashlib.sha256(raw).hexdigest() != saved["sha256"]:
                        raise RuntimeError("SOURCE_BYTES_CHANGED")
                results.append(saved)
                continue
            record = {"id": identity, "url": url, "purpose": purpose,
                      "retrieved_at": datetime.now(timezone.utc).isoformat(),
                      "historical_known_at": None, "human_reviewed": False}
            try:
                with client.stream("GET", url, headers={"User-Agent": "Mozilla/5.0"}) as response:
                    record.update(http_status=response.status_code, content_type=response.headers.get("content-type", ""))
                    if response.status_code != 200:
                        record["status"] = "http_error_or_redirect"
                    else:
                        chunks, size = [], 0
                        for block in response.iter_bytes():
                            size += len(block)
                            if size > 32 * 1024**2:
                                raise ValueError("PUBLIC_SOURCE_SIZE_LIMIT")
                            chunks.append(block)
                        raw = b"".join(chunks)
                        if extension == "pdf" and not raw.startswith(b"%PDF-"):
                            record["status"] = "pdf_signature_invalid"
                        else:
                            path = OUTPUT / (identity + "." + extension)
                            with path.open("xb") as handle:
                                handle.write(raw)
                            record.update(status="saved_unreviewed", bytes=size, sha256=hashlib.sha256(raw).hexdigest(),
                                          local_path=path.relative_to(ROOT).as_posix())
            except (httpx.HTTPError, ValueError) as exc:
                record.update(status="fetch_failed", error_category=type(exc).__name__)
            with receipt.open("x") as handle:
                json.dump(record, handle, ensure_ascii=False, sort_keys=True, indent=2)
            results.append(record)
            print(json.dumps({key: record.get(key) for key in ("id", "status", "http_status", "bytes")}), flush=True)
    (OUTPUT / "index.json").write_text(json.dumps({"schema_version": "lqw-pilot-public-sources-v1", "sources": results,
        "paid_api_calls": 0, "human_review_created": False, "historical_download_is_not_publication": True}, ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
