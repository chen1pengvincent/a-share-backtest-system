"""M3 补证链驱动：发现→下载→解析→交叉校验→证据登记→生成 r020→预检。

用法（在 M3ROOT 下）::

    .venv/bin/python source/scripts/m3_supplement.py collect     # 联网取原件（串行、限速）
    .venv/bin/python source/scripts/m3_supplement.py register    # 解析+校验+登记证据与索引
    .venv/bin/python source/scripts/m3_supplement.py version     # 生成 data2-r020-supplemented
    .venv/bin/python source/scripts/m3_supplement.py audit       # 复核版本摘要与不变项

网络阶段只做“取得并落盘”，不做判断；解析与登记阶段完全离线，可重复运行得到相同摘要。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

M3ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(M3ROOT / "source"))

from lqw import supplement as sp  # noqa: E402
from lqw.data_integrity import EvidenceRecord, EvidenceStore, value_hash  # noqa: E402

import os
DATA_R019 = M3ROOT / "m2" / "data2-r019-conservative-visibility"
LEDGER = Path(os.environ.get(
    "TS_LEDGER",
    str(M3ROOT / "provider-ledgers" / "cn-historical-a"),
))
M3 = M3ROOT / "m3"
ACQ = M3 / "acquisition"
STATE = M3 / "state"
EVIDENCE_ROOT = M3 / "evidence-store"
R020 = M2 = M3ROOT / "m2" / "data2-r020-supplemented"
HOLDOUT = M3 / "holdout-2018.json"

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/126.0.0.0 Safari/537.36")
RATE_LIMIT_SECONDS = 1.2
_TIMING = {"last": 0.0, "requests": 0}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _throttle() -> None:
    delta = time.time() - _TIMING["last"]
    if delta < RATE_LIMIT_SECONDS:
        time.sleep(RATE_LIMIT_SECONDS - delta)


def _request(url: str, *, method: str, params: dict | None = None) -> tuple[bytes, dict]:
    """串行取得原始字节，回执记录 URL、参数、时刻、状态与摘要。"""
    _throttle()
    headers = {"User-Agent": UA, "Referer": "http://www.cninfo.com.cn/", "Accept": "*/*"}
    data = None
    if method == "POST":
        data = urllib.parse.urlencode(params or {}, doseq=True).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=40) as response:
            raw, status = response.read(), response.status
    except urllib.error.HTTPError as error:
        raise sp.SupplementRefused("supplement_http_error", "网络请求失败", url=url,
                                   http_status=error.code) from error
    _TIMING["last"] = time.time()
    _TIMING["requests"] += 1
    return raw, {"url": url, "method": method, "params": params or {}, "http_status": status,
                 "acquired_at": now(), "body_sha256": sp.sha256_bytes(raw), "body_size": len(raw)}


def _write_receipt(directory: Path, name: str, raw: bytes, receipt: dict) -> dict:
    directory.mkdir(parents=True, exist_ok=True)
    body_path = directory / f"{name}.body"
    body_path.write_bytes(raw)
    receipt = dict(receipt, body_file=body_path.name)
    receipt_path = directory / f"{name}.receipt.json"
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    return {"receipt_path": str(receipt_path), "body_path": str(body_path),
            "body_sha256": receipt["body_sha256"], "body_size": receipt["body_size"],
            "http_status": receipt["http_status"], "acquired_at": receipt["acquired_at"],
            "url": receipt["url"], "params": receipt["params"]}


def _cached(directory: Path, name: str, signature: dict) -> dict | None:
    path = directory / f"{name}.receipt.json"
    if not path.is_file():
        return None
    payload = json.loads(path.read_text())
    if payload.get("params") != signature:
        return None
    body = directory / payload["body_file"]
    if not body.is_file() or sp.sha256_file(body) != payload["body_sha256"]:
        return None
    return {"receipt_path": str(path), "body_path": str(body), "body_sha256": payload["body_sha256"],
            "body_size": payload["body_size"], "http_status": payload["http_status"],
            "acquired_at": payload["acquired_at"], "url": payload["url"], "params": payload["params"],
            "cached": True}


def _load_holdout() -> list[dict]:
    payload = json.loads(HOLDOUT.read_text())
    return payload["selected"]


def _corporate() -> dict:
    return json.loads((DATA_R019 / "corporate.json").read_text())


def _events_by_id() -> dict[str, dict]:
    corporate = _corporate()
    return {event["event_id"]: event
            for event in corporate.get("distributions", []) + corporate.get("share_exchanges", [])}


def command_collect(args) -> dict:
    ACQ.mkdir(parents=True, exist_ok=True)
    STATE.mkdir(parents=True, exist_ok=True)
    selected = _load_holdout()
    events = _events_by_id()
    results = []
    for row in selected:
        directory = ACQ / row["code"].split(".")[0]
        code6, market = row["code"].split(".")[0], row["market"]
        event = events[row["event_id"]]
        entry: dict = {"code": row["code"], "security_id": row["security_id"],
                       "event_id": row["event_id"], "directory": str(directory)}
        # 1) orgId
        signature = {"keyWord": code6, "maxNum": "10"}
        cached = _cached(directory, "topsearch", signature) if not args.refresh else None
        if cached is None:
            raw, receipt = _request("http://www.cninfo.com.cn/new/information/topSearch/query",
                                    method="POST", params=signature)
            cached = _write_receipt(directory, "topsearch", raw, receipt)
        entry["topsearch"] = cached
        matches = [item for item in json.loads(Path(cached["body_path"]).read_text())
                   if str(item.get("code")) == code6]
        if len(matches) != 1:
            raise sp.SupplementRefused("supplement_orgid_ambiguous", "证券代码未能唯一定位公告主体",
                                       code=row["code"], matches=len(matches))
        org_id = matches[0]["orgId"]
        entry["org_id"] = org_id
        entry["issuer_name"] = matches[0].get("zwjc")
        entry["delisted"] = matches[0].get("delisted")

        # 2) 公告检索：以实施公告日为中心的窄窗口
        imp = datetime.strptime(event["implementation_announcement_date"], "%Y-%m-%d")
        window = f"{(imp - timedelta(days=10)).date()}~{(imp + timedelta(days=10)).date()}"
        query = {"pageNum": "1", "pageSize": "30", "column": market.lower(), "tabName": "fulltext",
                 "plate": "", "stock": f"{code6},{org_id}", "searchkey": "", "secDate": "",
                 "tdate": "", "type": "", "trade": "", "seDate": window}
        cached = _cached(directory, "announcements", query) if not args.refresh else None
        if cached is None:
            raw, receipt = _request("http://www.cninfo.com.cn/new/hisAnnouncement/query",
                                    method="POST", params=query)
            cached = _write_receipt(directory, "announcements", raw, receipt)
        entry["query"] = cached
        payload = json.loads(Path(cached["body_path"]).read_text())
        announcements = payload.get("announcements") or []
        wanted = [item for item in announcements
                  if any(kind in str(item.get("announcementTitle", ""))
                         for kind in ("权益分派实施公告", "分红派息实施公告", "派息实施公告"))]
        # 交易所时间戳是 UTC 毫秒；公告以北京时间归档，比较日期必须先转到 +08:00。
        on_day = [item for item in wanted
                  if datetime.fromtimestamp(int(item["announcementTime"]) / 1000, timezone.utc)
                     .astimezone(timezone(timedelta(hours=8)))
                     .date().isoformat() == event["implementation_announcement_date"]]
        # 公告自身的发布日期必须等于事件登记的实施公告日；否则 implementation_announcement_date 没有证明。
        if not on_day:
            raise sp.SupplementRefused("supplement_notice_date_mismatch",
                                       "窗口内没有与实施公告日一致的权益分派实施公告",
                                       security_code=row["code"],
                                       expected=event["implementation_announcement_date"],
                                       candidates=[i.get("announcementTitle") for i in wanted])
        chosen = on_day
        if len(chosen) != 1:
            raise sp.SupplementRefused("supplement_notice_not_unique", "实施公告未能唯一确定",
                                       code=row["code"], candidates=[i.get("announcementTitle") for i in chosen])
        notice = chosen[0]
        entry["announcement"] = {"title": notice.get("announcementTitle"),
                                 "time_ms": notice.get("announcementTime"),
                                 "adjunct_url": notice.get("adjunctUrl"),
                                 "sec_code": notice.get("secCode")}

        # 3) PDF 原件
        pdf_url = "http://static.cninfo.com.cn/" + str(notice["adjunctUrl"]).lstrip("/")
        signature = {"url": pdf_url}
        cached = _cached(directory, "notice-pdf", signature) if not args.refresh else None
        if cached is None:
            raw, receipt = _request(pdf_url, method="GET")
            if not raw.startswith(b"%PDF"):
                raise sp.SupplementRefused("supplement_pdf_signature", "下载内容不是 PDF", url=pdf_url,
                                           head=raw[:20].hex())
            receipt = dict(receipt, params=signature)
            cached = _write_receipt(directory, "notice-pdf", raw, receipt)
        cached["extension"] = "pdf"
        entry["pdf"] = cached
        results.append(entry)
        print(f"[collect] {row['code']} org={org_id} notice={entry['announcement']['title']} "
              f"pdf={cached['body_sha256'][:16]} ({cached['body_size']}B) "
              f"{'cached' if cached.get('cached') else 'fetched'}")

    state = {"schema": sp.SCHEMA, "phase": "collect", "created_at": now(),
             "rate_limit_seconds": RATE_LIMIT_SECONDS, "requests_this_run": _TIMING["requests"],
             "entries": results}
    path = STATE / "acquisition.json"
    path.write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n")
    print(f"[collect] {len(results)} 个事件，{_TIMING['requests']} 次网络请求，状态写入 {path}")
    return state


def _visible_from_ms(time_ms) -> str | None:
    if not time_ms:
        return None
    moment = datetime.fromtimestamp(int(time_ms) / 1000, timezone.utc).astimezone(timezone(timedelta(hours=8)))
    return moment.date().isoformat() + "T23:59:59+08:00"


def _announcement_proves(notice: sp.ParsedNotice) -> list[str]:
    proves = set(sp.ANNOUNCEMENT_PROVES)
    for field in ("pay_date", "share_available_date"):
        if notice.claims.get(field):
            proves.add(field)
    return sorted(proves)


def _ensure_evidence(store: EvidenceStore, record: EvidenceRecord) -> EvidenceRecord:
    """登记原件；已登记则核对内容完全一致，绝不覆盖。"""
    try:
        return store.add(record)
    except FileExistsError:
        stored = json.loads((Path(store.root) / __import__("lqw.data_integrity", fromlist=["value_hash"])
                             .value_hash(record.evidence_id) / "record.json").read_text())
        existing = EvidenceRecord(**stored)
        if (existing.evidence_id, existing.sha256, tuple(existing.event_ids)) != (
                record.evidence_id, record.sha256, tuple(record.event_ids)):
            raise sp.SupplementRefused("supplement_evidence_identity", "同身份证据内容不一致",
                                       evidence_id=record.evidence_id)
        return existing


def _provider_receipt(event: dict) -> tuple[Path, Path]:
    """按事件原始行里的响应体摘要，在本地供应商台账中定位回执与响应体。"""
    rows = event.get("original_rows") or []
    if len(rows) != 1:
        raise sp.SupplementRefused("supplement_original_rows", "事件缺少唯一的供应商原始行",
                                   event_id=event["event_id"], rows=len(rows))
    body_sha = rows[0]["body_sha256"]
    body = LEDGER / "bodies" / f"{body_sha}.bin"
    if not body.is_file():
        raise sp.SupplementRefused("supplement_provider_body_missing", "供应商响应体不在本地台账",
                                   event_id=event["event_id"], body_sha256=body_sha)
    # 回执：只读前 512 字节匹配 body_sha256，避免把 25,950 个回执全部载入内存
    needle = f'"body_sha256":"{body_sha}"'.encode()
    for candidate in sorted((LEDGER / "receipts").glob("*.json"), key=lambda p: int(p.stem)):
        with candidate.open("rb") as stream:
            if needle in stream.read(512):
                return candidate, body
    raise sp.SupplementRefused("supplement_provider_receipt_missing", "找不到该响应体的回执",
                               event_id=event["event_id"], body_sha256=body_sha)


def command_register(args) -> dict:
    STATE.mkdir(parents=True, exist_ok=True)
    acquisition = json.loads((STATE / "acquisition.json").read_text())
    events = _events_by_id()
    store = EvidenceStore(EVIDENCE_ROOT)
    records: list[dict] = []
    receipts: list[dict] = []
    reconciliations: list[dict] = []
    review_version = "m3-1"

    for entry in acquisition["entries"]:
        event = events[entry["event_id"]]
        code = entry["code"].upper()
        # --- 供应商原件与回执
        receipt_path, body_path = _provider_receipt(event)
        provider_receipt = sp.load_receipt(receipt_path, LEDGER)
        rows = sp.read_provider_rows(provider_receipt)
        row = sp.select_provider_row(rows, code=code, ex_date=event["ex_date"])
        provider = sp.provider_claims(row)
        # --- 公告原件
        pdf_path = Path(entry["pdf"]["body_path"])
        notice = sp.parse_implementation_notice(sp.pdf_text(pdf_path))
        announcement_sha = sp.sha256_file(pdf_path)
        if announcement_sha != entry["pdf"]["body_sha256"]:
            raise sp.SupplementRefused("supplement_pdf_hash_drift", "公告原件字节与取得回执不一致",
                                       path=str(pdf_path))
        # --- 三方逐字段校验
        reconciliation = sp.reconcile(event, provider, notice.claims)
        if not reconciliation.ok:
            raise sp.SupplementRefused("supplement_claim_mismatch", "补证值与事件现值不一致",
                                       event_id=event["event_id"], mismatches=list(reconciliation.mismatches))

        # --- 登记两份原件（公告 + 供应商响应体），回执旁置
        announcement_record = _ensure_evidence(store, EvidenceRecord(
            evidence_id=announcement_sha, source_type="issuer_announcement",
            original_url=entry["pdf"]["url"], local_path=str(pdf_path),
            sha256=announcement_sha, acquired_at=entry["pdf"]["acquired_at"], published_at=None,
            earliest_visible_at=_visible_from_ms(entry["announcement"]["time_ms"]),
            security_ids=[event["security_id"]], event_ids=[event["event_id"]],
            proves=_announcement_proves(notice),
            not_certified=["account_settlement", "cash_actual_credited_per_share", "zero_fraction_allocation",
                           "joinquant_backtest_result", "exact_publication_instant"],
            parser_version=sp.ANNOUNCEMENT_PARSER, review_version=review_version))
        announcement_id = announcement_record.evidence_id
        records.append(announcement_record.to_dict())

        provider_record = _ensure_evidence(store, EvidenceRecord(
            evidence_id=provider_receipt.body_sha256, source_type="provider_raw_response",
            original_url="https://api.tushare.pro", local_path=str(body_path),
            sha256=provider_receipt.body_sha256, acquired_at=provider_receipt.acquired_at,
            published_at=None, earliest_visible_at=None,
            security_ids=[event["security_id"]], event_ids=[event["event_id"]],
            proves=list(sp.RECEIPT_PROVES),
            not_certified=["historical_visibility", "account_settlement", "zero_fraction_allocation"],
            parser_version=sp.RECEIPT_PARSER, review_version=review_version))
        provider_id = provider_record.evidence_id
        records.append(provider_record.to_dict())

        receipts.append({"evidence_id": provider_id,
                         "receipt_path": str(receipt_path),
                         "receipt_sha256": sp.sha256_file(receipt_path),
                         "body_path": str(body_path), "body_sha256": provider_receipt.body_sha256,
                         "api": provider_receipt.api, "params": provider_receipt.params,
                         "acquired_at": provider_receipt.acquired_at,
                         "row_index": event["original_rows"][0].get("row_index")})
        receipts.append({"evidence_id": announcement_id,
                         "receipt_path": entry["pdf"]["receipt_path"],
                         "receipt_sha256": sp.sha256_file(Path(entry["pdf"]["receipt_path"])),
                         "body_path": entry["pdf"]["body_path"],
                         "body_sha256": announcement_sha,
                         "api": entry["pdf"]["url"], "params": entry["pdf"]["params"],
                         "acquired_at": entry["pdf"]["acquired_at"], "row_index": None})
        reconciliations.append({
            "event_id": event["event_id"], "security_id": event["security_id"], "code": code,
            "announcement_evidence_id": announcement_id, "provider_evidence_id": provider_id,
            "provider_claims": provider, "announcement_claims": notice.claims,
            "announcement_notes": notice.notes,
            "event_values": reconciliation.claims, "mismatches": list(reconciliation.mismatches)})
        print(f"[register] {code} {event['event_id'][:20]} announcements+provider ok "
              f"(claims={len(notice.claims)}, provider={len(provider)})")

    state = {"schema": sp.SCHEMA, "phase": "register", "created_at": now(),
             "records": records, "acquisition_records": receipts, "reconciliations": reconciliations,
             "evidence_root": str(EVIDENCE_ROOT),
             "parser_versions": {"announcement": sp.ANNOUNCEMENT_PARSER, "provider": sp.RECEIPT_PARSER},
             "review_version": review_version}
    path = STATE / "registration.json"
    path.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    print(f"[register] 登记 {len(records)} 份原件，状态写入 {path}")
    return state


def _index_payload(registration: dict, base_index: dict) -> dict:
    return {
        "schema": sp.INDEX_SCHEMA,
        "records": registration["records"],
        "acquisition_records": registration["acquisition_records"],
        "reconciliations": registration["reconciliations"],
        "conversion_coverage": {
            "distribution_events": len(registration["reconciliations"]),
            "issuer_documents": len(registration["reconciliations"]),
            "provider_raw_responses": len(registration["reconciliations"]),
            "account_settlements": 0,
            "share_exchange_events": 0,
        },
        "evidence_root": registration["evidence_root"],
        "base_index_sha256": sp.sha256_file(DATA_R019 / "evidence-index.json"),
        "base_dataset": str(DATA_R019),
        "base_records": len(base_index.get("records") or []),
        "parser_versions": registration["parser_versions"],
        "limits": ["公告只证明公开条款，不证明账户实收", "供应商响应体不证明历史可见性",
                   "本次只覆盖冻结清单内的 4 个事件，其余事件仍需补证"],
        "online_joinquant_rerun_performed": False,
    }


def command_version(args) -> dict:
    registration = json.loads((STATE / "registration.json").read_text())
    base_manifest = json.loads((DATA_R019 / "manifest.json").read_text())
    base_index = json.loads((DATA_R019 / "evidence-index.json").read_text())
    base_corporate = json.loads((DATA_R019 / "corporate.json").read_text())

    # 1) 把基线记录的原件收进本版本证据库：路径可以搬家，字节与摘要保持不变
    store = EvidenceStore(EVIDENCE_ROOT)
    adopted: list[dict] = []
    relocated = 0
    for record in base_index["records"]:
        path = Path(record["local_path"])
        if EVIDENCE_ROOT in path.parents:
            adopted.append(record)
            continue
        destination = EVIDENCE_ROOT / value_hash(record["evidence_id"])
        if destination.is_dir():
            stored = EvidenceRecord(**json.loads((destination / "record.json").read_text()))
        else:
            stored = store.add(EvidenceRecord(**record))
        relocated += 1
        if stored.sha256 != record["sha256"]:
            raise sp.SupplementRefused("supplement_evidence_identity", "搬家后的原件摘要与旧记录不一致",
                                       evidence_id=record["evidence_id"])
        adopted.append(stored.to_dict())
    base_index["records"] = adopted

    # 2) 现有记录 + 新记录：身份冲突即拒绝（不做覆盖）
    merged: dict[str, dict] = {record["evidence_id"]: record for record in base_index["records"]}
    for record in registration["records"]:
        if record["evidence_id"] in merged and merged[record["evidence_id"]] != record:
            raise sp.SupplementRefused("supplement_evidence_identity", "同一证据身份指向不同原件",
                                       evidence_id=record["evidence_id"])
        merged[record["evidence_id"]] = record
    index = _index_payload(registration, base_index)
    index["records"] = [merged[key] for key in sorted(merged)]

    # 3) 事件追加公告来源引用与逐字段复核值（经济条款不变）
    by_event = {row["event_id"]: row for row in registration["reconciliations"]}
    touched = []
    for event in base_corporate.get("distributions", []):
        row = by_event.get(event["event_id"])
        if row is None:
            continue
        sources = [source for source in (event.get("sources") or []) if source.get("id") != row["announcement_evidence_id"]]
        sources.append({"id": row["announcement_evidence_id"],
                        "kind": "issuer_announcement",
                        "verified_claims": {field: value for field, value in row["event_values"].items()
                                            if value not in (None, "None")}})
        sources.append({"id": row["provider_evidence_id"], "kind": "provider_raw_response",
                        "verified_claims": dict(row["provider_claims"])})
        refs = list(event.get("source_refs") or [])
        for ref in (row["announcement_evidence_id"], row["provider_evidence_id"]):
            if ref not in refs:
                refs.append(ref)
        before = {key: event.get(key) for key in ("cash_gross_per_share", "bonus_ratio", "retained_ratio",
                                                  "record_date", "ex_date", "pay_date",
                                                  "share_available_date", "implementation_announcement_date")}
        event["source_refs"] = refs
        event["sources"] = sources
        after = {key: event.get(key) for key in before}
        if before != after:
            raise sp.SupplementRefused("supplement_economic_change", "登记过程改变了经济条款",
                                       event_id=event["event_id"], before=before, after=after)
        touched.append({"event_id": event["event_id"], "source_refs": refs,
                        "announcement_evidence_id": row["announcement_evidence_id"],
                        "provider_evidence_id": row["provider_evidence_id"]})
    missing = set(by_event) - {row["event_id"] for row in touched}
    if missing:
        raise sp.SupplementRefused("supplement_event_not_found", "冻结事件在主数据中不存在", missing=sorted(missing))

    # 3) 写入新版本目录：行情与元数据按字节复用，公司行动与证据索引是新对象
    if R020.exists():
        if not args.force:
            raise sp.SupplementRefused("supplement_version_exists", "目标版本已存在，使用 --force 重建",
                                       path=str(R020))
        shutil.rmtree(R020)
    R020.mkdir(parents=True)
    for name in ("bars.npz", "day_index.npz", "meta.json"):
        target = R020 / name
        try:
            target.hardlink_to(DATA_R019 / name)
        except OSError:
            shutil.copy2(DATA_R019 / name, target)
    for name in ("300329-verified-distribution.json", "share-exchange-input.json",
                 "data-integrity-repair.json", "provenance-report.json"):
        source = DATA_R019 / name
        if source.is_file():
            shutil.copy2(source, R020 / name)
    (R020 / "corporate.json").write_text(json.dumps(base_corporate, ensure_ascii=False, sort_keys=True))
    (R020 / "evidence-index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1, sort_keys=True) + "\n")

    # 4) 清单：继承未变项，记录变化项与新文件摘要
    manifest = dict(base_manifest)
    manifest["data_integrity_revision"] = {
        "base_dataset": str(DATA_R019),
        "base_manifest_sha256": sp.sha256_file(DATA_R019 / "manifest.json"),
        "base_index_sha256": sp.sha256_file(DATA_R019 / "evidence-index.json"),
        "economic_observations_changed": False,
        "provenance_changes": ["corporate.json: source_refs/sources 追加公告与供应商原件标识",
                               "evidence-index.json: 追加公告与供应商响应体记录及逐字段复核值"],
        "unchanged_files": ["bars.npz", "day_index.npz", "meta.json"],
        "supplement_report": "supplement-report.json",
        "holdout_sha256": sp.sha256_file(HOLDOUT),
        "script_sha256": sp.sha256_file(Path(__file__)),
        "module_sha256": sp.sha256_file(M3ROOT / "source" / "lqw" / "supplement.py"),
        "events_supplemented": len(touched),
    }
    report = {
        "schema": sp.SCHEMA,
        "strategy": "freeze-holdout → CNINFO 实施公告 + 供应商响应体 → 三方逐字段校验 → 证据登记 → 新版本",
        "base_originals_relocated": relocated,
        "self_contained_evidence": True,
        "events": [{"event_id": row["event_id"], "code": row["code"],
                    "announcement_evidence_id": row["announcement_evidence_id"],
                    "provider_evidence_id": row["provider_evidence_id"],
                    "claims": row["announcement_claims"],
                    "provider_claims": row["provider_claims"],
                    "event_values": row["event_values"],
                    "notes": row["announcement_notes"]} for row in registration["reconciliations"]],
        "guardrails": {"economic_terms_unchanged": True, "majority_vote": False,
                       "silent_network_during_formal_run": False,
                       "account_settlement_claimed": False},
    }
    (R020 / "supplement-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    manifest["files_sha256"] = {name: sp.sha256_file(R020 / name) for name in
                                ("bars.npz", "day_index.npz", "corporate.json", "meta.json",
                                 "300329-verified-distribution.json", "share-exchange-input.json",
                                 "provenance-report.json", "data-integrity-repair.json",
                                 "evidence-index.json", "supplement-report.json")
                                if (R020 / name).is_file()}
    manifest["evidence_index"] = "evidence-index.json"
    (R020 / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True) + "\n")

    summary = {"schema": sp.SCHEMA, "phase": "version", "created_at": now(), "version": str(R020),
               "manifest_sha256": sp.sha256_file(R020 / "manifest.json"),
               "evidence_index_sha256": sp.sha256_file(R020 / "evidence-index.json"),
               "corporate_sha256": sp.sha256_file(R020 / "corporate.json"),
               "events_supplemented": len(touched), "touched": touched,
               "files": manifest["files_sha256"]}
    (STATE / "version.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    print(f"[version] {R020} 事件 {len(touched)}；manifest {summary['manifest_sha256'][:16]}")
    return summary


def command_audit(args) -> dict:
    summary = json.loads((STATE / "version.json").read_text())
    manifest = json.loads((R020 / "manifest.json").read_text())
    problems = []
    for name, expected in manifest["files_sha256"].items():
        actual = sp.sha256_file(R020 / name)
        if actual != expected:
            problems.append({"file": name, "expected": expected, "actual": actual})
    base = json.loads((DATA_R019 / "manifest.json").read_text())
    for name in ("bars.npz", "day_index.npz", "meta.json"):
        if base["files_sha256"][name] != manifest["files_sha256"][name]:
            problems.append({"file": name, "problem": "未变化文件摘要漂移"})
    base_corporate = json.loads((DATA_R019 / "corporate.json").read_text())
    new_corporate = json.loads((R020 / "corporate.json").read_text())
    economic = ("cash_gross_per_share", "bonus_ratio", "retained_ratio", "record_date", "ex_date",
                "pay_date", "share_available_date", "implementation_announcement_date", "kind",
                "security_id", "event_id")
    base_events = {event["event_id"]: event for event in base_corporate["distributions"]}
    new_events = {event["event_id"]: event for event in new_corporate["distributions"]}
    if set(base_events) != set(new_events):
        problems.append({"problem": "事件集合发生变化", "base": len(base_events), "new": len(new_events)})
    changed = [event["event_id"] for event in base_events
               if any(base_events[event].get(key) != new_events.get(event, {}).get(key) for key in economic)]
    if changed:
        problems.append({"problem": "经济条款发生变化", "events": changed[:10]})
    for split in ("issues", "share_exchanges"):
        if json.dumps(base_corporate.get(split), sort_keys=True) != json.dumps(new_corporate.get(split), sort_keys=True):
            problems.append({"problem": f"{split} 发生变化"})
    result = {"schema": sp.SCHEMA, "phase": "audit", "created_at": now(), "problems": problems,
              "checked_files": len(manifest["files_sha256"]), "events": len(new_events),
              "manifest_sha256": sp.sha256_file(R020 / "manifest.json"),
              "evidence_index_sha256": sp.sha256_file(R020 / "evidence-index.json"),
              "events_supplemented": summary["events_supplemented"]}
    (STATE / "audit.json").write_text(json.dumps(result, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    if problems:
        raise SystemExit(f"[audit] 复核失败：{problems}")
    print(f"[audit] 通过：{result['checked_files']} 个文件摘要一致，{result['events']} 个事件经济条款未变")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="M3 通用补证链")
    parser.add_argument("command", choices=("collect", "register", "version", "audit"))
    parser.add_argument("--refresh", action="store_true", help="忽略本地回执，重新取原件")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的目标版本")
    args = parser.parse_args()
    {"collect": command_collect, "register": command_register,
     "version": command_version, "audit": command_audit}[args.command](args)


if __name__ == "__main__":
    main()
