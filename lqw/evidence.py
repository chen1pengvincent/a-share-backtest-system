"""Explicit local import and human review of source-bound evidence packages.

Integrity is mechanical. Historical truth requires a separate recorded review;
an imported document cannot grant itself authority on this machine.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
from urllib.parse import urlparse, parse_qs
import uuid

from .store import canonical, digest, utcnow, StoreError

PACK_FORMAT = "lqw-evidence-pack-v1"
MAX_PACK = 8 * 1024**2
MAX_SOURCE = 64 * 1024**2
MAX_FACT_FILE = 2 * 1024**3
MAX_TOTAL = 32 * 1024**3
SHA = re.compile(r"[0-9a-f]{64}\Z")
SOURCE_ID = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
FACT_TABLES = {"publications", "states", "corporate_actions", "corporate_action_coverage", "price_limit_exemptions"}
CONTRACTS = ("identity", "calendar", "raw_prices", "corporate_actions", "historical_rules", "point_in_time")


class EvidenceError(ValueError):
    pass


def _read_json(raw):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError
            value[key] = item
        return value
    try:
        return json.loads(raw, object_pairs_hook=unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError):
        raise EvidenceError("证据JSON存在重复字段、非法数值或编码错误。") from None


def _open(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise EvidenceError("证据来源必须是普通文件。")
        return os.fdopen(fd, "rb")
    except OSError:
        raise EvidenceError("证据文件无法安全打开。") from None


def source_payload(sha, size):
    return {"sha256": sha, "path": f"evidence-sources/{sha}.bin", "bytes": size}


def checked_source(store, identity, *, preview=False):
    document = store.get_document(identity)
    sha = document.get("sha256")
    if document.get("kind") != "evidence_source" or not isinstance(sha, str) or not SHA.fullmatch(sha) or identity != "evidence-source-" + sha or document.get("path") != f"evidence-sources/{sha}.bin" or type(document.get("bytes")) is not int or not 0 <= document["bytes"] <= MAX_FACT_FILE:
        raise EvidenceError("证据来源登记格式不一致。")
    path = store.root / document["path"]
    if path.parent.is_symlink():
        raise EvidenceError("证据来源目录不能是符号链接。")
    result, size, prefix = hashlib.sha256(), 0, bytearray()
    with _open(path) as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            result.update(block)
            if preview and len(prefix) < 256 * 1024 + 1:
                prefix.extend(block[:256 * 1024 + 1 - len(prefix)])
            size += len(block)
            if size > document["bytes"]:
                raise EvidenceError("证据来源实际体积超过登记。")
    if size != document["bytes"] or result.hexdigest() != sha:
        raise EvidenceError("证据来源文件发生变化。")
    with store.connect() as db:
        row = db.execute("SELECT owner_id,size,sha256 FROM files WHERE path=?", (document["path"],)).fetchone()
    if row is None or tuple(row) != (identity, size, sha):
        raise EvidenceError("证据来源文件没有完整归属登记。")
    return (document, bytes(prefix)) if preview else document


def _publish_source(store, sha, size):
    identity = "evidence-source-" + sha
    payload = source_payload(sha, size)
    raw, checksum = canonical(payload), digest(payload)
    record = (payload["path"], identity, size, sha)
    with store.freeze(), store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT kind,payload_sha256 FROM documents WHERE id=?", (identity,)).fetchone()
        if old and tuple(old) != ("evidence_source", checksum):
            raise EvidenceError("相同来源指纹对应不同登记内容。")
        old_file = db.execute("SELECT owner_id,size,sha256 FROM files WHERE path=?", (record[0],)).fetchone()
        if old_file and tuple(old_file) != record[1:]:
            raise EvidenceError("来源文件已经属于其他内容。")
        db.execute("INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)", (identity, "evidence_source", utcnow(), raw, checksum))
        db.execute("INSERT OR IGNORE INTO files VALUES(?,?,?,?)", record)
    return identity


def _copy_source(store, path, sha, size, *, fact_rows=None, cancelled=None):
    directory = store.root / "evidence-sources"
    if directory.is_symlink():
        raise EvidenceError("证据来源目录不能是符号链接。")
    directory.mkdir(exist_ok=True, mode=0o700)
    target = directory / (sha + ".bin")
    temporary = directory / (".import-" + uuid.uuid4().hex)
    result, count, total = hashlib.sha256(), 0, 0
    try:
        with _open(path) as source, temporary.open("xb") as destination:
            while True:
                block = source.readline(1024**2 + 1) if fact_rows is not None else source.read(1024**2)
                if not block:
                    break
                total += len(block)
                if total > size:
                    raise EvidenceError("证据来源在导入过程中变大。")
                if fact_rows is not None:
                    count += 1
                    if count > fact_rows or len(block) > 1024**2 or not block.endswith(b"\n"):
                        raise EvidenceError("事实文件行数、行长或换行不符合合同。")
                    row = _read_json(block)
                    if not isinstance(row, dict) or (canonical(row) + "\n").encode() != block:
                        raise EvidenceError("事实文件必须逐行保存规范JSON对象。")
                if cancelled and cancelled():
                    raise EvidenceError("证据导入已取消，未认证资料。")
                result.update(block)
                destination.write(block)
            destination.flush()
            os.fsync(destination.fileno())
        if total != size or result.hexdigest() != sha or (fact_rows is not None and count != fact_rows):
            raise EvidenceError("证据来源内容或实际行数与清单不一致。")
        temporary.chmod(0o444)
        with store.freeze():
            if target.exists() or target.is_symlink():
                with _open(target) as existing:
                    check = hashlib.file_digest(existing, "sha256").hexdigest()
                if check != sha:
                    raise EvidenceError("既有不可变来源文件已发生变化。")
                temporary.unlink()
            else:
                temporary.rename(target)
            return _publish_source(store, sha, size)
    finally:
        temporary.unlink(missing_ok=True)


def import_pack(store, path, *, cancelled=None):
    path = Path(path).expanduser().absolute()
    if path.is_symlink():
        raise EvidenceError("证据包不能是符号链接。")
    with _open(path) as source:
        raw = source.read(MAX_PACK + 1)
    if len(raw) > MAX_PACK:
        raise EvidenceError("证据包目录超过8MiB；逐条事实须使用受指纹保护的JSONL文件。")
    pack = _read_json(raw)
    if not isinstance(pack, dict) or pack.get("schema_version") != PACK_FORMAT or not isinstance(pack.get("sources"), list) or not 1 <= len(pack["sources"]) <= 10_000:
        raise EvidenceError("证据包格式或来源清单不完整。")
    from .migration import _no_credentials, MigrationError
    try:
        _no_credentials(pack)
    except MigrationError:
        raise EvidenceError("证据包包含凭据字段，不能导入研究资料。") from None
    from .normalization import evidence_fact_files, checked_vendor_code_mappings, checked_raw_scope_exclusions, checked_evidence_scope, NormalizationError
    try:
        facts = {item["source_id"]: item for item in evidence_fact_files(pack)}
        checked_vendor_code_mappings(store, pack)
        checked_raw_scope_exclusions(store, pack)
        checked_evidence_scope(pack)
    except NormalizationError:
        raise EvidenceError("事实分片、供应商代码映射或范围外证明无效；须核对格式、来源及原始集合引用。") from None
    sources, total, ids = [], 0, set()
    base = path.parent.resolve()
    for row in pack["sources"]:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not SOURCE_ID.fullmatch(row["id"]) or row["id"] in ids or not isinstance(row.get("sha256"), str) or not SHA.fullmatch(row["sha256"]):
            raise EvidenceError("来源身份或指纹无效。")
        ids.add(row["id"])
        relative = row.get("path")
        if not isinstance(relative, str) or "\\" in relative or not relative.startswith("evidence-sources/") or any(part in {"", ".", ".."} for part in relative.split("/")):
            raise EvidenceError("来源路径必须位于证据包旁的 evidence-sources 目录。")
        source_path = base
        for part in relative.split("/"):
            source_path /= part
            if source_path.is_symlink():
                raise EvidenceError("证据来源不允许符号链接。")
        url = urlparse(row.get("url", ""))
        if url.scheme != "https" or not url.hostname or url.username or url.password or set(k.lower() for k in parse_qs(url.query)) & {"token", "key", "api_key", "password", "secret", "access_token"}:
            raise EvidenceError("来源须填写无凭据的HTTPS原文地址。")
        from .normalization import _timestamp
        try:
            retrieved = _timestamp(row.get("retrieved_at"))
            if row.get("published_at") is not None and _timestamp(row["published_at"]) > retrieved:
                raise ValueError
        except ValueError:
            raise EvidenceError("来源收录时间或声称的公开时间无效。") from None
        with _open(source_path) as source:
            size = os.fstat(source.fileno()).st_size
        if size > (MAX_FACT_FILE if row["id"] in facts else MAX_SOURCE):
            raise EvidenceError("证据来源文件超过体积上限。")
        total += size
        if total > MAX_TOTAL:
            raise EvidenceError("证据包来源总量超过32GiB。")
        if row.get("bytes") is not None and row["bytes"] != size:
            raise EvidenceError("来源文件体积与声明不一致。")
        sources.append((row, source_path, size))
    if set(facts) - ids:
        raise EvidenceError("事实分片引用了不存在的来源。")
    if shutil.disk_usage(store.root).free < total + 64 * 1024**2:
        raise EvidenceError("磁盘空间不足以完整导入来源；未开始复制。")
    stored, pack = [], deepcopy(pack)
    for index, (source, source_path, size) in enumerate(sources):
        identity = _copy_source(store, source_path, source["sha256"], size,
            fact_rows=facts.get(source["id"], {}).get("rows"), cancelled=cancelled)
        stored.append(identity)
        pack["sources"][index].update(path=f"evidence-sources/{source['sha256']}.bin", bytes=size)
    from .normalization import evidence_facts_hash, evidence_pack_identity
    identity = evidence_pack_identity(pack)
    payload = {"schema_version": "lqw-evidence-pack-document-v1", "pack_sha256": digest(pack),
        "facts_sha256": evidence_facts_hash(pack), "pack": pack, "source_ids": sorted(set(stored))}
    document = store.add_document("evidence_pack", payload, identity)
    return {"id": document["id"], "pack_sha256": payload["pack_sha256"], "source_count": len(sources),
        "source_bytes": total, "review_status": "unreviewed", "message": "来源文件已核对完整性；尚未证明历史事实，需要独立逐项审查。"}


def checked_pack(store, identity):
    from .normalization import evidence_pack_identity, evidence_facts_hash, checked_vendor_code_mappings, checked_raw_scope_exclusions, checked_evidence_scope, NormalizationError
    doc = store.get_document(identity)
    pack = doc.get("pack")
    if doc.get("kind") != "evidence_pack" or not isinstance(pack, dict) or evidence_pack_identity(pack) != identity or doc.get("pack_sha256") != digest(pack) or doc.get("facts_sha256") != evidence_facts_hash(pack):
        raise EvidenceError("证据包内容与登记指纹不一致。")
    try:
        checked_vendor_code_mappings(store, pack)
        checked_raw_scope_exclusions(store, pack)
        checked_evidence_scope(pack)
    except NormalizationError:
        raise EvidenceError("供应商代码映射、范围外证明或其原始集合引用不完整。") from None
    expected_ids = sorted({"evidence-source-" + row["sha256"] for row in pack["sources"]})
    if doc.get("source_ids") != expected_ids:
        raise EvidenceError("证据包来源引用不闭合。")
    for source_id in expected_ids:
        checked_source(store, source_id)
    return doc


def review_status(store, doc):
    from .normalization import _local_review, _Issues
    return _local_review(store, doc["pack"], doc["id"], _Issues())


def review_pack(store, identity, body):
    if set(body) != {"contracts", "source_review_confirmed", "review_note"} or body["source_review_confirmed"] is not True or not isinstance(body["contracts"], dict) or set(body["contracts"]) != set(CONTRACTS) or any(value is not True for value in body["contracts"].values()):
        raise EvidenceError("必须逐项核对六类事实与原文，并明确确认这次人工审查。")
    note = body["review_note"]
    if not isinstance(note, str) or not 20 <= len(note.strip()) <= 4000:
        raise EvidenceError("请记录20至4000字的核对依据、适用范围和来源。")
    with store.freeze():
        doc = checked_pack(store, identity)
        pack = doc["pack"]
        record_id = "evidence-review-" + uuid.uuid4().hex
        receipt = {"schema_version": "lqw-local-evidence-review-v1", "decision": "accepted", "reviewer_kind": "human",
            "review_record_id": record_id, "reviewed_at": utcnow(), "pack_sha256": doc["pack_sha256"],
            "facts_sha256": doc["facts_sha256"], "sources": sorted([{"source_id": row["id"], "sha256": row["sha256"]} for row in pack["sources"]], key=lambda item: item["source_id"]),
            "contracts": dict(body["contracts"])}
        audit = store.add_document("evidence_review", {**receipt, "evidence_pack_id": identity, "review_note": note,
            "meaning": "用户在本机逐项核对并确认来源事实；不是程序自动识别权威。"}, record_id)
        # Failure before this final local grant remains fail-closed. This key
        # is intentionally absent from the migration metadata allowlist.
        reviews = store.meta("evidence_reviews", {})
        reviews[identity] = receipt
        store.set_meta("evidence_reviews", reviews)
        return audit


def require_snapshot_review(store, snapshot, *, purpose=None):
    metadata = snapshot.metadata if hasattr(snapshot, "metadata") else snapshot
    if metadata.get("evidence") == "research_model":
        from .daily_research import require_qualification
        require_qualification(store, metadata, purpose=purpose)
        return
    if metadata.get("evidence") != "verified":
        return
    from .research_scope import checked_scope, ScopeError
    try:
        scope = checked_scope(metadata.get("research_scope"))
    except ScopeError:
        raise EvidenceError("有限研究范围损坏，不能开始研究。") from None
    if scope is not None and purpose not in {"backtest", "replay"}:
        raise EvidenceError("此数据仅验收了冻结个案的固定回测及原输入复算，不能用于其他研究或调度。")
    pack_id = metadata.get("source", {}).get("evidence_pack_id")
    if not isinstance(pack_id, str):
        raise EvidenceError("真实数据缺少本机可核对的来源审查登记，不能开始新的研究。")
    doc = checked_pack(store, pack_id)
    review = review_status(store, doc)
    if review["status"] != "accepted":
        raise EvidenceError("真实数据的来源尚未在本机审查；历史结果可查看，新的研究暂不能开始。")
    if metadata.get("source", {}).get("evidence_pack_sha256") != doc["pack_sha256"]:
        raise EvidenceError("真实数据与已审来源包不一致。")
    if metadata.get("research_scope") != doc["pack"].get("research_scope"):
        raise EvidenceError("真实数据的适用范围与已审来源包不一致。")
    snapshot_id = metadata.get("id") or metadata.get("snapshot_id")
    local = store.meta("normalized_snapshots", {}).get(snapshot_id, {})
    if local.get("evidence_pack_id") != pack_id or local.get("pack_sha256") != doc["pack_sha256"] or local.get("facts_sha256") != doc["facts_sha256"]:
        raise EvidenceError("此真实快照尚未在本机由已审来源重新整理核验；导入的历史结果仍可查看。")
    try:
        report = store.get_document(local["normalization_id"])
    except (KeyError, TypeError):
        raise EvidenceError("本机资料核验回执缺少对应报告。") from None
    if report.get("kind") != "normalization" or report.get("status") != "completed" or report.get("snapshot_id") != snapshot_id:
        raise EvidenceError("本机资料核验回执与结果不一致。")


def publish_normalization(store, output):
    """Publish the report and a local acceptance receipt; no portable self-grant."""
    from .build_info import build_identity
    payload = {"status": output["status"], "snapshot_id": output.get("snapshot_id"),
               "report": output["report"], "provenance": build_identity()}
    identity = "normalization-" + digest(payload)
    with store.freeze():
        if output.get("snapshot_id") is not None:
            if output["status"] != "completed":
                raise EvidenceError("未通过的整理结果不能发布可研究快照。")
            pack_id = output["report"].get("evidence_pack_id")
            pack = checked_pack(store, pack_id)
            if review_status(store, pack)["status"] != "accepted":
                raise EvidenceError("整理结束时人工来源审查已无法核验，未发布快照。")
            store.publish_snapshot_files(output["snapshot_id"])
        document = store.add_document("normalization", payload, identity)
        if output.get("snapshot_id") is not None:
            receipts = store.meta("normalized_snapshots", {})
            receipts[output["snapshot_id"]] = {"normalization_id": identity, "evidence_pack_id": pack_id,
                "pack_sha256": pack["pack_sha256"], "facts_sha256": pack["facts_sha256"]}
            store.set_meta("normalized_snapshots", receipts)
    return document


def source_preview(store, pack_id, source_id):
    doc = store.get_document(pack_id)
    if doc.get("kind") != "evidence_pack":
        raise EvidenceError("所选记录不是证据包。")
    source = next((row for row in doc["pack"]["sources"] if row["id"] == source_id), None)
    if source is None:
        raise EvidenceError("证据包没有所选来源。")
    checked, raw = checked_source(store, "evidence-source-" + source["sha256"], preview=True)
    try:
        text = raw[:256 * 1024].decode("utf-8")
        if "\x00" in text:
            text = None
    except UnicodeError:
        text = None
    return {"source_id": source_id, "sha256": source["sha256"], "bytes": checked["bytes"],
        "encoding": "utf-8" if text is not None else "binary", "text": text,
        "truncated": len(raw) > 256 * 1024, "local_path": str(store.root / checked["path"]),
        "message": "仅展示原文文本，不执行HTML或脚本。" if text is not None else "这是二进制来源，请用本机阅读器核对完整文件。"}
