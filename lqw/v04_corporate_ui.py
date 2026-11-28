"""Reviewable company-action evidence and guarded account repair boundary."""
from __future__ import annotations
import base64
import hashlib
import json
import os
from pathlib import Path
from .contracts import ResearchBlocked, iso_date
from .store import digest, utcnow
from .v04_inputs import timestamp, availability_time
from . import v04_execution as execution


def save_source(store, body):
    name = body.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 120 or Path(name).name != name:
        raise ResearchBlocked("v04_corporate_source_name", "请选择具有明确文件名的原件。")
    suffix = Path(name).suffix.lower()
    if suffix not in {".pdf", ".txt", ".json"}:
        raise ResearchBlocked("v04_corporate_source_type", "公司行为原件支持PDF、UTF-8文本或JSON。")
    try:
        raw = base64.b64decode(body.get("content_base64", ""), validate=True)
    except (ValueError, TypeError):
        raise ResearchBlocked("v04_corporate_source_bytes", "原件文件内容无效。") from None
    if not 0 < len(raw) <= 600 * 1024:
        raise ResearchBlocked("v04_corporate_source_size", "单份原件须为1至614400字节；大文件请选相关完整公告或分册。")
    if suffix == ".pdf" and not raw.startswith(b"%PDF-"):
        raise ResearchBlocked("v04_corporate_source_type", "文件内容不是PDF。")
    if suffix != ".pdf":
        try:
            raw.decode("utf-8")
            if suffix == ".json":
                from .migration import _no_credentials
                _no_credentials(json.loads(raw))
        except (UnicodeError, ValueError):
            raise ResearchBlocked("v04_corporate_source_type", "文本或JSON原件不能正确读取。") from None
    reason = body.get("description")
    if not isinstance(reason, str) or not reason.strip():
        raise ResearchBlocked("v04_corporate_source_description", "请说明原件名称及其中用于核验的条款或页码。")
    acquired = utcnow()
    published = body.get("published_at") or None
    if published and timestamp(published) > timestamp(acquired):
        raise ResearchBlocked("v04_corporate_source_time", "声明的公开时间晚于实际上传时间，须核对原件。")
    sha = hashlib.sha256(raw).hexdigest()
    source = {"id": sha, "published_at": published, "publication_time_status": "user_declared" if published else "unknown",
        "acquired_at": acquired, "validated_at": utcnow(), "original_name": name, "description": reason,
        "source_url": body.get("source_url") or None, "evidence_kind": "recorded",
        "availability_evidence": {"kind": "observed_original_upload", "available_no_later_than": acquired, "source_ref": sha}}
    availability_time(source, source_ref=sha)
    identity = "v04-corporate-source-" + digest(source)
    folder = store.root / "v04-evidence" / identity
    if folder.is_symlink() or not folder.resolve().is_relative_to(store.root.resolve()):
        raise ResearchBlocked("v04_corporate_source_path", "原件保存路径无效。")
    with store.freeze():
        folder.mkdir(parents=True, exist_ok=False)
        path = folder / (sha + suffix)
        with path.open("xb") as stream:
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())
        path.chmod(0o444)
        record = store.add_document("v04_independent_evidence", {"schema_version": "v04-corporate-source-1", "source": source,
            "path": path.relative_to(store.root).as_posix(), "sha256": sha, "bytes": len(raw)}, identity)
        store.register_files(identity, folder)
        from .migration import seal_v04_files
        seal_v04_files(store, identity)
        return record


def _source(store, identity):
    record = store.get_document(identity)
    if record["kind"] != "v04_independent_evidence" or record.get("schema_version") != "v04-corporate-source-1":
        raise ResearchBlocked("v04_corporate_source_reference", "补证须引用已保存的公司行为原件。")
    path = store.root / record["path"]
    if (path.is_symlink() or not path.resolve().is_relative_to(store.root.resolve()) or not path.is_file()
            or path.stat().st_size != record["bytes"] or hashlib.sha256(path.read_bytes()).hexdigest() != record["sha256"]):
        raise ResearchBlocked("v04_corporate_source_hash", "补证原件内容与保存指纹不一致。")
    return record


def overview(store, account_id, dataset_id=None):
    from .v04_corporate_evidence import known_issue_terms
    account = execution.get_account(store, account_id)
    blocks = list(account.get("corporate_blocks", {}).values())
    securities = {lot["security_id"] for lot in account["lots"]} | {block["security_id"] for block in blocks}
    actions = {right["action"]["revision_id"]: right["action"] for right in account.get("corporate_rights", {}).values()}
    issues = {block["issue_id"] + ":" + block["security_id"]: {"issue_id": block["issue_id"],
        "security_id": block["security_id"], "issue": block["source_issue"]}
        for block in blocks if block.get("source_issue") is not None}
    for item in issues.values():
        try:
            item["known_terms"] = known_issue_terms(item["issue"])
        except ResearchBlocked as error:
            item["completion_requirement"] = str(error)
    if dataset_id:
        from .v04_service import load_dataset
        dataset = load_dataset(store, dataset_id)
        actions.update({action["revision_id"]: action for action in dataset.iter_corporate_actions(securities=securities)})
        if hasattr(dataset, "close"):
            dataset.close()
    return {"account_id": account_id, "account_revision": account["revision"], "corporate_policy": account.get("corporate_policy"),
        "blocks": blocks, "rights": list(account.get("corporate_rights", {}).values()), "actions": list(actions.values()),
        "source_issues": list(issues.values()),
        "sources": [record for record in store.iter_documents("v04_independent_evidence") if record.get("schema_version") == "v04-corporate-source-1"],
        "interpretation": "分红应收、现金到账及新增股份按各自日期处理；人工补证只解除已经试算通过的具体事项。"}


def preview(store, account_id, body):
    from .v04_service import load_dataset
    from .v04_corporate import enrich_action, preview_review_action, complete_source_issue, registration_snapshot
    from .v04_corporate_evidence import issue_identity
    dataset = load_dataset(store, body["dataset_id"])
    source = _source(store, body["source_id"])
    issue = None
    try:
        if body.get("source_issue_id"):
            sid = body.get("security_id")
            if sid not in dataset.securities:
                raise ResearchBlocked("v04_corporate_issue_reference", "补证证券不属于所选资料。")
            issue = next((value for value in dataset.iter_corporate_issues(securities=[sid])
                          if issue_identity(value) == body["source_issue_id"]), None)
            if issue is None:
                raise ResearchBlocked("v04_corporate_issue_reference", "所选资料没有该原件缺项。")
            state = execution.get_account(store, account_id)
            selected = [state.get("corporate_blocks", {}).get(key) for key in body.get("review_ids", [])]
            if not selected or any(not block or block.get("issue_id") != body["source_issue_id"] or block["security_id"] != sid for block in selected):
                raise ResearchBlocked("v04_corporate_issue_reference", "须选择该证券同一原件问题的已有核验项。")
            issue = selected[0]["source_issue"]
            action = complete_source_issue(issue, body.get("terms"), source=source["source"], security_id=sid)
            base_event_id = base_revision_id = None
        else:
            action = dataset.find_corporate_action(body.get("event_id"), body.get("revision_id"))
            if action is None:
                raise ResearchBlocked("v04_corporate_action_reference", "所选资料没有该事件的精确版本。")
            base_event_id, base_revision_id = action["event_id"], action["revision_id"]
            action = enrich_action(action, body.get("amendments", {}), source=source["source"])
    finally:
        if hasattr(dataset, "close"):
            dataset.close()
    request = {"action": action, "review_ids": body["review_ids"], "evidence": {"reason": body["reason"], "source_refs": [source["source"]["id"]]},
        "effective_date": iso_date(body["effective_date"]), "business_event_id": body["business_event_id"], "allocation": body.get("allocation")}
    with store.freeze():
        if issue is not None:
            request.update(source_issue=issue, registration=registration_snapshot(store, account_id,
                action["security_id"], action["record_date"]))
        result = preview_review_action(store, account_id, **request)
        value = {"account_id": account_id, "dataset_id": body["dataset_id"], "source_id": body["source_id"], "request": request,
                 "base_event_id": base_event_id, "base_revision_id": base_revision_id, "amendments": body.get("amendments", {}),
                 "account_revision": result["account_revision"], "impact": result["impact"], "event": result["event"], "previewed_at": utcnow()}
        if issue is not None:
            value.update(source_issue_id=body["source_issue_id"], security_id=action["security_id"], terms=body["terms"])
        identity = "v04-corporate-preview-" + digest(value)
        return store.add_document("v04_corporate_preview", value, identity)


def apply_preview(store, account_id, preview_id):
    from .v04_corporate import review_action
    record = store.get_document(preview_id)
    if record["kind"] != "v04_corporate_preview" or record["account_id"] != account_id:
        raise ResearchBlocked("v04_corporate_preview", "补证预览与所选账户不一致。")
    result_id = "v04-corporate-applied-" + digest(preview_id)
    with store.freeze():
        try:
            return store.get_document(result_id)
        except KeyError:
            pass
        _source(store, record["source_id"])
        current = execution.get_account(store, account_id)
        if current["revision"] != record["account_revision"]:
            # Recover an interrupted response only if this exact business event
            # already committed; a different account change needs a new preview.
            with store.connect() as db:
                previous = execution._operation(db, account_id, record["request"]["business_event_id"], "account_event", record["event"])
            if previous is None:
                raise ResearchBlocked("v04_corporate_preview_stale", "预览后账户已有变化，请重新预览再处理。")
        result = review_action(store, account_id, **record["request"])
        return store.add_document("v04_corporate_applied", {"preview_id": preview_id, "account_id": account_id,
            "result": result, "status": "applied", "next_step": "后续正常公司行为处理会按补充原件继续权益、股份和到账；本次未回填历史处理时刻。"}, result_id)
