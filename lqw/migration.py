"""Consistent, bounded and credential-free workspace transport.

A workspace is a reference graph, not just a bag of files. Both directions of
that graph and the content-addressed snapshots are checked before publication.
Imported strategy code is never executed by this validator.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import date
import hashlib
from . import _filelock as fcntl
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import tempfile
import uuid
import unicodedata
import zipfile

from .build_info import build_identity
from .store import Store, StoreError, SCHEMA_VERSION, canonical, utcnow
from . import __version__
from .v04_inputs import MAX_DATASET_BYTES
from .v04_plan_storage import decode_plan, reject_misplaced_envelope, PlanStorageError
from .v04_account_storage import decode_account, load_account, COMPONENT_KIND, AccountStorageError

FORMAT = "lqw-migration-v1"
SECTIONED_FORMAT = "lqw-migration-v2"
READABLE_APP_VERSIONS = {"0.1.0", "0.2.0", "0.4.0"}
MAX_EXPANDED = 50 * 1024**3
MAX_FILES = 250000
MAX_MANIFEST = 16 * 1024**2
MAX_MANIFEST_SECTION = 1024**2
MAX_SECTION_ENTRIES = 4096
MAX_DIRECTORY_BYTES = 128 * 1024**2
MAX_RECORD = 256 * 1024**2
MAX_ROW_GROUP = 512 * 1024**2
SAFE_META = ("schema_version", "settings", "active_strategy_id", "daily_start_date", "migration_origin")
SECRET_FIELDS = {"token", "api_key", "apikey", "access_token", "refresh_token", "password", "secret", "client_secret", "authorization"}
V04_FILE_PREFIXES = ("v04-originals/", "v04-evidence/")
V04_FILE_OWNER_KINDS = {"v04_dataset", "v04_research_registration", "v04_independent_evidence", "v04_macro_source", "v04_update_receipt"}
SNAPSHOT_METADATA = ("evidence", "coverage", "quality", "warnings", "source", "price_basis", "volume_unit", "benchmark_kind", "research_scope", "daily_research")


class MigrationError(ValueError):
    pass


def _hash(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def _decode(raw):
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise MigrationError("JSON 包含重复字段。")
            result[key] = value
        return result
    def constant(_):
        raise MigrationError("数据包包含非法数值。")
    loader = json.load if hasattr(raw, "read") else json.loads
    return loader(raw, object_pairs_hook=pairs, parse_constant=constant)


def _read_v04_dataset(path):
    from .v04_inputs import Dataset
    if path.name == "dataset.sqlite":
        from .v04_partitioned import open_partitioned
        value = open_partitioned(path)
        _no_credentials(value.metadata_header)
        for rows in (value.iter_corporate_actions(), value.iter_corporate_issues(), value.iter_corporate_no_distributions()):
            for row in rows:
                _no_credentials(row)
        for row in value.iter_bars():
            _no_credentials(row)
        return value
    with path.open("r", encoding="utf-8") as source:
        value = _decode(source)
    _no_credentials(value)
    return Dataset(value)


def _no_credentials(value):
    if isinstance(value, dict):
        native_permission_report = False
        if value.get("schema_version") == "lqw-native-notification-1":
            from .native_notifications import validate_report
            try:
                validate_report(value)
                native_permission_report = True
            except (TypeError, ValueError):
                raise MigrationError("通知权限回执格式无效，不能作为凭据检查例外。") from None
        for key, item in value.items():
            if key == "authorization" and native_permission_report:
                continue  # Strict enum in the complete native report, never a token.
            if key.lower().replace("-", "_") in SECRET_FIELDS and item not in (None, "", False):
                raise MigrationError("版本内容含凭据字段；请从业务记录移除后再导出。")
            _no_credentials(item)
    elif isinstance(value, list):
        for item in value:
            _no_credentials(item)


def _safe_name(name):
    if not isinstance(name, str):
        raise MigrationError("数据包路径无效。")
    path = PurePosixPath(name)
    if not name or "\\" in name or "\x00" in name or path.is_absolute() or any(part in ("", ".", "..") for part in name.split("/")) or ":" in name or path.as_posix() != name:
        raise MigrationError("数据包包含不安全路径。")
    return name


def _portable_v04_content(path):
    """Inspect structured evidence for credential fields without altering bytes."""
    if path.suffix.lower() not in {".json", ".bin"}:
        return
    with path.open("rb") as stream:
        start = stream.read(256).lstrip()
    if path.suffix.lower() == ".bin" and not start.startswith((b"{", b"[")):
        return
    if path.stat().st_size > MAX_RECORD:
        raise MigrationError("原件JSON超过安全凭据检查上限。")
    try:
        _no_credentials(_decode(path.read_bytes()))
    except (UnicodeDecodeError, json.JSONDecodeError):
        if path.suffix.lower() == ".bin":
            return  # Invalid provider envelopes remain exact opaque error bytes.
        raise MigrationError("已登记原件JSON无法完整核验。") from None


def seal_v04_files(store, owner_id=None):
    """Append immutable portable manifests for already registered source files.

    Original documents, file owners and bytes remain unchanged. Call after
    register_files when saving additional originals or independent evidence.
    """
    from .store import digest
    manifests = []
    with store.freeze(), store.connect() as db:
        grouped = {}
        for row in db.execute("SELECT path,owner_id,size,sha256 FROM files ORDER BY owner_id,path"):
            if not row["path"].startswith(V04_FILE_PREFIXES) or (owner_id is not None and row["owner_id"] != owner_id):
                continue
            name = _safe_name(row["path"]); path = _local_file(store.root, name)
            if path.stat().st_size != row["size"] or _hash(path) != row["sha256"]:
                raise MigrationError("原件文件与已登记哈希不一致，不能封存迁移清单。")
            _portable_v04_content(path)
            grouped.setdefault(row["owner_id"], []).append({"path": name, "size": row["size"], "sha256": row["sha256"]})
        for owner, entries in grouped.items():
            record = store.get_document(owner)
            if record["kind"] not in V04_FILE_OWNER_KINDS:
                raise MigrationError("原件文件归属不是已支持的v0.4资料或证据记录。")
            payload = {"schema_version": "v04-file-manifest-1", "owner_id": owner, "owner_kind": record["kind"],
                "files": entries, "files_sha256": digest(entries)}
            manifests.append(store.add_document("v04_file_manifest", payload, "v04-file-manifest-" + digest(payload)))
    return manifests


def _local_file(root, name):
    current = Path(root)
    for part in _safe_name(name).split("/"):
        current = current / part
        if current.is_symlink():
            raise MigrationError("迁移文件路径不允许符号链接。")
    if not current.is_file() or not current.resolve().is_relative_to(root):
        raise MigrationError("迁移引用的文件不存在。")
    return current


def _sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _build_manifest(value):
    if not isinstance(value, dict) or value.get("app_version") not in READABLE_APP_VERSIONS or not _sha256(value.get("source_sha256")) or not isinstance(value.get("files"), dict) or not value["files"]:
        raise MigrationError("缺少可核验的源代码构建清单。")
    if any(not isinstance(value.get(key), str) or not value[key] for key in ("python", "sqlite", "architecture")):
        raise MigrationError("构建清单缺少运行库身份。")
    _no_credentials(value)
    for name, sha in value["files"].items():
        _safe_name(name)
        if not _sha256(sha):
            raise MigrationError("构建清单文件哈希无效。")
    expected = hashlib.sha256(json.dumps(value["files"], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if expected != value["source_sha256"]:
        raise MigrationError("构建清单与源码身份不一致。")
    return value


def _file_list_digest(files):
    value = hashlib.sha256(b"[")
    for index, item in enumerate(files):
        if index:
            value.update(b",")
        value.update(canonical(item).encode())
    value.update(b"]")
    return value.hexdigest()


def _manifest_sections(files):
    """Canonical file-list fragments, each bounded before it is allocated."""
    rows, size, number = [], 2, 0
    for item in files:
        raw = canonical(item).encode()
        if len(raw) + 2 > MAX_MANIFEST_SECTION:
            raise MigrationError("单个文件清单条目超过分片上限。")
        if rows and (size + len(raw) + 1 > MAX_MANIFEST_SECTION or len(rows) >= MAX_SECTION_ENTRIES):
            yield f"migration-manifests/files-{number:06d}.json", b"[" + b",".join(rows) + b"]", len(rows)
            rows, size, number = [], 2, number + 1
        size += len(raw) + bool(rows)
        rows.append(raw)
    if rows:
        yield f"migration-manifests/files-{number:06d}.json", b"[" + b",".join(rows) + b"]", len(rows)


def _transport_manifest(manifest):
    """Choose v1 for small packages, v2 for a complete bounded file directory."""
    files = manifest["files"]
    if not files or len(files) + 1 > MAX_FILES:
        raise MigrationError("数据包文件数量超出限制。")
    # Measure before encoding the complete old directory. Large lists are only
    # encoded one entry or one <=1 MiB section at a time.
    estimated = len(canonical({**manifest, "files": []}).encode()) + sum(len(canonical(item).encode()) for item in files) + len(files) - 1
    if estimated > MAX_DIRECTORY_BYTES:
        raise MigrationError("完整文件目录超过128MiB安全边界。")
    if estimated <= MAX_MANIFEST:
        return manifest, []
    sections = [{"path": name, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "entries": count}
                for name, raw, count in _manifest_sections(files)]
    top = {key: value for key, value in manifest.items() if key != "files"}
    top.update(format=SECTIONED_FORMAT, file_sections=sections, file_count=len(files),
               files_bytes=sum(item["size"] for item in files), file_entries_sha256=_file_list_digest(files))
    if len(files) + len(sections) + 1 > MAX_FILES or len(canonical(top).encode()) > MAX_MANIFEST:
        raise MigrationError("数据包文件或分片清单数量超出限制。")
    return top, sections


def _read_transport_files(archive, manifest):
    if manifest["format"] == FORMAT:
        if "file_sections" in manifest:
            raise MigrationError("旧格式不能混入分片清单。")
        return manifest.get("files"), set()
    if "files" in manifest:
        raise MigrationError("分片格式不能包含另一份完整文件清单。")
    sections = manifest.get("file_sections")
    count = manifest.get("file_count")
    if (not isinstance(sections, list) or not sections or len(sections) > MAX_FILES
            or type(count) is not int or not 0 < count < MAX_FILES
            or type(manifest.get("files_bytes")) is not int or not 0 <= manifest["files_bytes"] <= MAX_EXPANDED
            or not _sha256(manifest.get("file_entries_sha256"))):
        raise MigrationError("分片文件清单总目录无效。")
    if (any(not isinstance(section, dict) or type(section.get("size")) is not int or section["size"] < 0 for section in sections)
            or sum(section["size"] for section in sections) > MAX_DIRECTORY_BYTES):
        raise MigrationError("完整文件目录超过128MiB安全边界。")
    files, names = [], set()
    for number, section in enumerate(sections):
        expected = f"migration-manifests/files-{number:06d}.json"
        if (not isinstance(section, dict) or set(section) != {"path", "size", "sha256", "entries"}
                or section.get("path") != expected or type(section.get("size")) is not int
                or not 2 <= section["size"] <= MAX_MANIFEST_SECTION or not _sha256(section.get("sha256"))
                or type(section.get("entries")) is not int or not 0 < section["entries"] <= MAX_SECTION_ENTRIES):
            raise MigrationError("文件清单分片身份或边界无效。")
        member = archive.getinfo(expected)
        if member.file_size != section["size"]:
            raise MigrationError("文件清单分片体积不一致。")
        raw = archive.read(member)
        if hashlib.sha256(raw).hexdigest() != section["sha256"]:
            raise MigrationError("文件清单分片指纹不一致。")
        rows = _decode(raw)
        if (not isinstance(rows, list) or len(rows) != section["entries"] or any(not isinstance(item, dict) or set(item) != {"path", "size", "sha256"} for item in rows)
                or canonical(rows).encode() != raw or len(files) + len(rows) > count):
            raise MigrationError("文件清单分片数量、内容或规范格式无效。")
        files.extend(rows); names.add(expected)
    if (len(files) != count or _file_list_digest(files) != manifest["file_entries_sha256"]
            or any(type(item.get("size")) is not int or item["size"] < 0 for item in files)
            or sum(item["size"] for item in files) != manifest["files_bytes"]):
        raise MigrationError("分片清单与总指纹、数量或体积不一致。")
    return files, names


def _validate_v04_documents(db, documents, root):
    """Validate the v0.4 graph without executing user strategy source."""
    from .contracts import ResearchBlocked
    from .store import digest
    from .v04_strategy import normalize_strategy, execution_configuration
    from .v04_execution import validate_execution_documents, _config, SCHEMA as EXECUTION_SCHEMA
    from .v04_macro_gate import normalize_rule, normalize_source, evaluate as evaluate_macro
    from .v04_macro_gate import RULE_SCHEMA, SOURCE_SCHEMA, DECISION_SCHEMA
    from .v04_inputs import timestamp
    from .v04_objects import resolve_summary, read_object, validate_summary
    root = Path(root)
    try:
        validate_execution_documents(db, documents)
        def need(identity, kind):
            row = documents.get(identity)
            if row is None or row[0] != kind:
                raise MigrationError("v0.4历史引用缺失或类型不匹配。")
            return row[1]
        def check(condition, message):
            if not condition:
                raise MigrationError(message)
        accounts, versions, datasets, portable_files = {}, {}, {}, {}
        for identity, (kind, payload) in documents.items():
            if kind == "v04_account_event":
                account_id = payload["account_id"]
                if account_id not in accounts or payload["sequence"] > accounts[account_id]["revision"]:
                    accounts[account_id] = payload["state"]
            elif kind == "v04_strategy":
                spec = normalize_strategy(payload.get("definition"))
                check(spec == payload["definition"] and payload.get("version") == spec["version"]
                      and identity == "v04-strategy-" + spec["version"], "v0.4策略定义和版本身份不一致。")
                check(payload.get("enabled") is False, "保存策略不能冒充已启用账户。")
                versions[spec["version"]] = spec
            elif kind == "v04_dataset":
                sha = payload.get("dataset_sha256")
                check(_sha256(sha) and identity == "v04-dataset-" + sha and _sha256(payload.get("file_sha256")), "v0.4资料身份或文件哈希无效。")
                from .v04_partitioned import SUPPORTED_FORMATS
                storage = payload.get("storage_format")
                check(storage is None or storage in SUPPORTED_FORMATS, "v0.4资料存储格式无效。")
                filename = "dataset.sqlite" if storage else "dataset.json"
                check(payload.get("data_file") == f"v04-inputs/{identity}/{filename}", "v0.4资料文件路径与内容身份不一致。")
                if payload.get("source_evidence_id"):
                    need(payload["source_evidence_id"], "v04_independent_evidence")
                datasets[identity] = payload
        def account(identity):
            check(identity in accounts, "v0.4记录引用不存在的持久账户。")
            return accounts[identity]
        def version(identity, account_id=None):
            check(identity in versions, "v0.4持仓或计划缺少绑定版本的完整策略定义。")
            if account_id is not None:
                check(versions[identity]["family_id"] == account(account_id)["strategy_family_id"], "v0.4策略版本与账户家族不一致。")
            return versions[identity]
        def snapshot(value):
            if not isinstance(value, dict) or value.get("schema_version") != EXECUTION_SCHEMA:
                raise MigrationError("v0.4历史结果中的账户格式无效。")
            event = need(value.get("last_event_id"), "v04_account_event")
            check(event["state"] == value, "v0.4历史结果中的账户与权威事件快照不一致。")
        def check_result(value, dataset_id=None):
            check(isinstance(value, dict), "v0.4研究结果必须是对象。")
            if value.get("account") is not None:
                snapshot(value["account"])
                check(value.get("account_id") == value["account"]["account_id"], "v0.4研究结果账户身份冲突。")
            if value.get("account_replay") is not None:
                snapshot(value["account_replay"]["account"])
                check(value.get("account") == value["account_replay"]["account"], "v0.4研究结果与重放账户不一致。")
            if value.get("dataset_id") is not None:
                data = need("v04-dataset-" + value["dataset_id"], "v04_dataset")
                check(dataset_id is None or data["dataset_sha256"] == need(dataset_id, "v04_dataset")["dataset_sha256"], "v0.4研究结果使用了另一份输入资料。")
            if value.get("strategy_version") is not None:
                version(value["strategy_version"], value.get("account_id"))
            if value.get("daily_details_external"):
                session_id = "v04-backtest-session-" + digest(value["account_id"])
                need(session_id, "v04_backtest_session")
                steps = sorted((identity for identity in documents.identities("v04_backtest_step", session_id=session_id)
                    if documents[identity][1].get("record")), key=lambda identity:documents.meta[identity][1]["date"])
                daily = value.get("daily")
                check(isinstance(daily, list) and len(daily) == len(steps), "v0.4报告的逐日决定数量与检查点不一致。")
                for entry, step_id in zip(daily, steps):
                    item = need(step_id, "v04_backtest_step")
                    check(entry.get("record_ref") == item.get("record_ref") and item.get("record_ref") is not None,
                          "v0.4报告的完整逐日决定与账户检查点引用不一致或有遗漏。")
                    full = read_object(root, item["record_ref"])
                    validate_summary(full, item["record"])
                    validate_summary(full, entry, embedded=True)
            if value.get("detail_mode") == "daily_artifacts":
                entries = value.get("daily_details", [])
                target_kind = "v04_layer_step" if "layer_index" in value else "v04_factor_step"
                signatures, row_count, first_checkpoint = set(), 0, None
                for entry in entries:
                    item = need(entry.get("checkpoint_id"), target_kind)
                    check(entry.get("date") == item["date"] and entry.get("detail_refs") == item["detail_refs"],
                          "v0.4完整因子报告与逐日样本检查点不一致。")
                    signatures.add(item["session_sha256"]); row_count += item["row_count"]
                    if first_checkpoint is None:
                        first_checkpoint = item
                check([entry["date"] for entry in entries] == sorted({entry["date"] for entry in entries})
                      and row_count == value.get("row_count"), "v0.4完整因子报告与逐日样本检查点不一致。")
                check(len(signatures) <= 1, "v0.4完整因子报告混合了不同研究检查点。")
                if first_checkpoint is not None:
                    selection = {"session_sha256": next(iter(signatures))}
                    if target_kind == "v04_layer_step":
                        selection.update(layer_index=value["layer_index"], factor_version=value["factor_version"])
                    check(sum(1 for _ in documents.identities(target_kind, **selection)) == len(entries), "v0.4完整因子报告遗漏已保存的日期。")
                    if target_kind == "v04_factor_step":
                        data = need("v04-dataset-" + first_checkpoint["signature"]["dataset_id"], "v04_dataset")
                        study = first_checkpoint["signature"]["study"]
                        if data.get("trading_calendar"):
                            check([entry["date"] for entry in entries] == [day for day in data["trading_calendar"] if study["start_date"] <= day <= study["end_date"]],
                                  "v0.4完整因子报告没有覆盖登记的全部日期。")
            for table, entries in value.get("table_details", {}).items():
                check(table in {"coverage", "execution_constraints"}, "v0.4报告包含未登记的明细表。")
                count = 0
                for entry in entries:
                    item = need(entry.get("checkpoint_id"), "v04_backtest_report_step")
                    check(entry.get("date") == item["date"] and entry.get("detail_refs") == item["detail_refs"], "v0.4报告明细引用重复或不一致。")
                    check(item["session_id"] == "v04-backtest-session-" + digest(value["account_id"]), "v0.4报告明细属于另一账户。")
                    count += item["detail_refs"]["tables"].get(table, {}).get("rows", 0)
                check([entry["date"] for entry in entries] == sorted({entry["date"] for entry in entries}), "v0.4报告明细引用重复或不一致。")
                expected_count = value["coverage"]["expected"] if table == "coverage" else value["execution_constraint_count"]
                check(count == expected_count,
                      "v0.4报告汇总与完整明细数量不一致。")
                session = need("v04-backtest-session-" + digest(value["account_id"]), "v04_backtest_session")
                data = need("v04-dataset-" + session["dataset_id"], "v04_dataset")
                if data.get("trading_calendar"):
                    from .v04_research import backtest_dates
                    check([entry["date"] for entry in entries] == backtest_dates(data["trading_calendar"], session["study"])[0],
                          "v0.4报告明细没有覆盖登记区间的全部日期。")
            for layer in value.get("strategy_factor_diagnostics", []):
                check_result(layer, dataset_id)
            for child in value.get("results", []):
                check_result(child, dataset_id)
        def prepared(value, account_id, reference=None):
            value = resolve_summary(root, value, reference)
            check(isinstance(value, dict) and isinstance(value.get("draft"), dict), "v0.4冻结准备记录不完整。")
            draft = value["draft"]
            check(draft.get("account_id") == account_id, "v0.4冻结准备归属另一账户。")
            version(draft["request"]["strategy_version"], account_id)
            version(draft["request"]["exit_version"], account_id)
        for identity, (kind, payload) in documents.items():
            if kind == "v04_update_config":
                from .v04_ingestion import normalize_config
                normalized = normalize_config(payload.get("definition"))
                need(normalized["seed_dataset_id"], "v04_dataset")
                check(payload == {"schema_version": "v04-update-config-1", "definition": normalized,
                    "enabled": False, "automatic_adoption": False} and identity == "v04-update-config-" + digest(payload), "v0.4更新配置身份或授权边界无效。")
            elif kind == "v04_update_session":
                config = need(payload.get("config_id"), "v04_update_config")["definition"]
                check(payload.get("purpose") in {"signal", "opening"} and payload.get("request_limit") == config["max_requests"]
                    and date.fromisoformat(payload["date"]).isoformat() == payload["date"] and identity == "v04-update-session-" + digest(payload), "v0.4更新作业身份、日期或预算无效。")
                attempts = list(documents.select("v04_update_attempt", session_id=identity))
                check(sorted(p.get("sequence") for p in attempts) == list(range(len(attempts))) and len(attempts) <= payload["request_limit"], "v0.4更新请求计数不连续或超过累计上限。")
            elif kind == "v04_update_attempt":
                from .v04_ingestion import FIELDS, LIMITS
                session = need(payload.get("session_id"), "v04_update_session")
                call = payload.get("request", {}); api = call.get("api")
                check(api in LIMITS and call.get("limit") == LIMITS[api] and call.get("fields") == FIELDS[api]
                    and isinstance(call.get("params"), dict) and not set(call["params"]) & {"token", "api_name", "fields", "limit", "offset"}
                    and payload.get("request_key") == digest(call) and type(payload.get("sequence")) is int
                    and identity == "v04-update-attempt-" + digest(payload), "v0.4更新请求或预算预留身份无效。")
                timestamp(payload["reserved_at"])
                if payload.get("observation") is not None:
                    from .v04_ingestion import validate_observation_contract
                    config = need(session["config_id"], "v04_update_config")["definition"]
                    observation = validate_observation_contract(payload["observation"], call,
                        day=session["date"], refresh_time=config["refresh_time"])
                    check(timestamp(payload["reserved_at"]) >= timestamp(observation["observe_not_before"]),
                          "v0.4观察请求早于已登记的刷新时刻。")
            elif kind == "v04_update_receipt":
                attempt = need(payload.get("attempt_id"), "v04_update_attempt")
                check(payload.get("session_id") == attempt["session_id"] and payload.get("request") == attempt["request"]
                    and payload.get("request_key") == attempt["request_key"] and type(payload.get("accepted")) is bool
                    and isinstance(payload.get("rows"), list) and payload.get("rows_sha256") == digest(payload["rows"])
                    and identity == "v04-update-receipt-" + digest(payload), "v0.4更新回执不匹配原请求或内容摘要。")
                timestamp(payload["validated_at"])
                if payload.get("acquired_at"):
                    timestamp(payload["acquired_at"])
                if payload.get("shared_provider_receipt") is not None:
                    from .v04_ingestion import validate_shared_receipt
                    session = need(attempt["session_id"], "v04_update_session")
                    config = need(session["config_id"], "v04_update_config")["definition"]
                    validate_shared_receipt(payload, attempt, expected_day=session["date"],
                                            expected_refresh_time=config["refresh_time"])
                if payload["accepted"]:
                    check(payload.get("status") in {"accepted", "accepted_empty"} and payload.get("raw_path")
                        and timestamp(payload["acquired_at"]) <= timestamp(payload["validated_at"])
                        and (payload.get("shared_provider_receipt") is not None or timestamp(attempt["reserved_at"]) <= timestamp(payload["acquired_at"])), "v0.4有效响应缺原件或实际校验时点。")
                else:
                    check(not payload["rows"] and payload.get("reusable") is False, "v0.4无效响应不能携带可重用观察。")
                if payload.get("raw_path"):
                    name = _safe_name(payload["raw_path"])
                    check(name == f"v04-originals/{payload['session_id']}/{payload['attempt_id']}/{payload['raw_sha256']}.bin"
                        and _sha256(payload["raw_sha256"]), "v0.4响应原件路径与作业身份不一致。")
                    actual = db.execute("SELECT owner_id,sha256 FROM files WHERE path=?", (name,)).fetchone()
                    check(actual is not None and tuple(actual) == (identity, payload["raw_sha256"]), "v0.4响应原件与回执归属不闭合。")
            elif kind == "v04_update_run":
                session = need(payload.get("session_id"), "v04_update_session")
                check(all(payload.get(key) == session[key] for key in ("config_id", "date", "purpose", "request_limit"))
                    and payload.get("status") in {"completed", "partial", "blocked", "cancelled"}
                    and payload.get("automatic_adoption") is False and identity == "v04-update-run-" + digest(payload), "v0.4更新结果归属或授权边界无效。")
                attempts = list(documents.identities("v04_update_attempt", session_id=payload["session_id"]))
                refs = payload.get("receipt_ids", [])
                check(isinstance(refs, list) and len(refs) == len(set(refs)) and type(payload.get("request_count")) is int
                    and 0 <= payload["request_count"] <= len(attempts) <= payload["request_limit"], "v0.4更新结果累计计数无效。")
                receipts = [need(ref, "v04_update_receipt") for ref in refs]
                check(all(r["session_id"] == payload["session_id"] for r in receipts)
                    and payload.get("source_refs") == sorted({r["raw_sha256"] for r in receipts if r.get("raw_sha256")})
                    and all(timestamp(r["validated_at"]) <= timestamp(payload["validated_at"]) for r in receipts), "v0.4更新结果原件引用或校验时序无效。")
                if payload.get("dataset_id"):
                    need(payload["dataset_id"], "v04_dataset")
                if payload.get("formal_signal_eligible"):
                    from .v04_inputs import cutoff
                    check(payload["status"] == "completed" and payload["purpose"] == "signal" and not payload.get("gaps")
                        and timestamp(payload["validated_at"]) <= cutoff(payload["date"]), "v0.4迟到或不完整更新不能声明信号资格。")
            elif kind == "v04_file_manifest":
                owner, owner_kind = payload.get("owner_id"), payload.get("owner_kind")
                check(owner_kind in V04_FILE_OWNER_KINDS, "v0.4原件清单归属类别无效。")
                need(owner, owner_kind)
                entries = payload.get("files")
                check(isinstance(entries, list) and bool(entries) and len(entries) <= MAX_FILES, "v0.4原件清单为空或过大。")
                names = []
                for item in entries:
                    check(isinstance(item, dict) and set(item) == {"path", "size", "sha256"}, "v0.4原件清单项字段无效。")
                    name = _safe_name(item["path"])
                    check(name.startswith(V04_FILE_PREFIXES) and type(item["size"]) is int and item["size"] >= 0 and _sha256(item["sha256"]), "v0.4原件清单路径或哈希无效。")
                    actual = db.execute("SELECT owner_id,size,sha256 FROM files WHERE path=?", (name,)).fetchone()
                    check(actual is not None and tuple(actual) == (owner, item["size"], item["sha256"]), "v0.4原件清单与文件归属登记不闭合。")
                    names.append(name)
                    portable_files.setdefault(owner, {})[name] = {"path": name, "owner_id": owner, "size": item["size"], "sha256": item["sha256"]}
                check(names == sorted(set(names)) and payload == {"schema_version": "v04-file-manifest-1", "owner_id": owner,
                    "owner_kind": owner_kind, "files": entries, "files_sha256": digest(entries)}
                    and identity == "v04-file-manifest-" + digest(payload), "v0.4原件清单身份或内容摘要不一致。")
            elif kind == "v04_independent_evidence" and payload.get("schema_version") == "v04-corporate-source-1":
                source = payload.get("source")
                from .v04_inputs import availability_time
                check(isinstance(source, dict) and identity == "v04-corporate-source-" + digest(source)
                      and source.get("id") == payload.get("sha256") and _sha256(payload["sha256"])
                      and payload.get("path", "").startswith("v04-evidence/" + identity + "/")
                      and type(payload.get("bytes")) is int and 0 < payload["bytes"] <= 600 * 1024,
                      "公司行为上传原件身份或文件边界不一致。")
                availability_time(source, source_ref=source["id"])
                original = db.execute("SELECT owner_id,size,sha256 FROM files WHERE path=?", (_safe_name(payload["path"]),)).fetchone()
                check(original is not None and tuple(original) == (identity, payload["bytes"], payload["sha256"]),
                      "公司行为原件说明与已封存文件的路径、大小或摘要不一致。")
            elif kind == "v04_corporate_preview":
                account(payload.get("account_id")); need(payload.get("dataset_id"), "v04_dataset")
                source = need(payload.get("source_id"), "v04_independent_evidence")
                check(source.get("schema_version") == "v04-corporate-source-1"
                      and identity == "v04-corporate-preview-" + digest(payload), "公司行为预览内容身份不一致。")
                from .v04_corporate import _review_event, validate_stage_evidence
                event = _review_event(payload["account_id"], **payload["request"])
                check(payload.get("event") == event and source["source"]["id"] in event["source_refs"], "公司行为预览与补证原件不一致。")
                history = documents.history(payload["account_id"], through_sequence=payload["account_revision"])
                check(bool(history) and history[-1]["sequence"] == payload["account_revision"], "公司行为预览账户版本不存在。")
                validate_stage_evidence(history, event, account_id=payload["account_id"])
                from .v04_corporate_ledger import transition
                before = history[-1]["state"]; after = transition(before, event)
                impact = payload.get("impact", {})
                check(impact.get("cash_before") == before["cash"] and impact.get("cash_after") == after["cash"]
                      and impact.get("lots_changed") == (before["lots"] != after["lots"])
                      and impact.get("cleared_review_ids") == event["review_ids"]
                      and impact.get("new_revision_id") == event["action"]["revision_id"], "公司行为预览影响不能由当时账户重算。")
            elif kind == "v04_corporate_applied":
                preview = need(payload.get("preview_id"), "v04_corporate_preview")
                check(identity == "v04-corporate-applied-" + digest(payload["preview_id"])
                      and payload.get("account_id") == preview["account_id"] and payload.get("status") == "applied", "公司行为补证应用身份不一致。")
                event = need(payload["result"]["event_id"], "v04_account_event")
                check(event["details"]["event"] == preview["event"], "公司行为补证与实际入账事件不一致。")
                snapshot(payload["result"]["account"])
            elif kind == "v04_macro_rule":
                rule = normalize_rule(payload.get("definition")); rule_hash = digest(rule)
                check(identity == "v04-macro-rule-" + rule_hash and payload == {"schema_version": RULE_SCHEMA,
                    "definition": rule, "version": rule_hash, "origin": "explicit_user_definition", "automatic_adoption": False,
                    "enabled": False}, "v0.4宏观规则定义、身份或明确采用记录不一致。")
            elif kind == "v04_macro_source":
                source = normalize_source({"name": payload.get("name"), "observations": payload.get("observations")})
                check(identity == "v04-macro-source-" + digest(source) and payload == {"schema_version": SOURCE_SCHEMA,
                    **source, "source_sha256": digest(source)}, "v0.4宏观来源内容、原件或版本身份不一致。")
            elif kind == "v04_macro_decision":
                rule = need(payload.get("rule_id"), "v04_macro_rule")
                source = need(payload["source_id"], "v04_macro_source") if payload.get("source_id") is not None else None
                key = {field: payload.get(field) for field in ("rule_id", "source_id", "date", "execution_mode")}
                def created_at(target):
                    return db.execute("SELECT created_at FROM documents WHERE id=?", (target,)).fetchone()[0]
                computed = evaluate_macro(rule["definition"], {"name": source["name"], "observations": source["observations"]} if source else None,
                    payload["date"], mode=payload["execution_mode"], rule_created_at=created_at(payload["rule_id"]),
                    source_created_at=created_at(payload["source_id"]) if source else None)
                check(identity == "v04-macro-decision-" + digest(key) and payload == {**computed, **key, "rule_version": rule["version"]},
                    "v0.4宏观逐日判断无法由绑定规则和原件重算。")
            elif kind == "v04_strategy_draft":
                check(isinstance(payload.get("definition"), dict) and isinstance(payload.get("reason"), str) and bool(payload["reason"].strip())
                      and payload.get("validation_status") == "incomplete_draft" and payload.get("enabled") is False
                      and identity == "v04-draft-" + digest([payload["definition"], payload["reason"]]), "v0.4未完成策略草稿内容或启用边界无效。")
            elif kind == "v04_conclusion":
                run = need(payload.get("run_id"), "v04_run")
                check(payload.get("decision") in {"continue", "reject", "candidate"} and payload.get("automatic_adoption") is False
                      and payload.get("research_status") == run["status"] and isinstance(payload.get("conclusion"), str)
                      and bool(payload["conclusion"].strip()), "v0.4研究结论状态或采用边界无效。")
                for key in ("supporting_evidence", "opposing_evidence", "limitations"):
                    check(isinstance(payload.get(key), list) and bool(payload[key]) and all(isinstance(value, str) and value.strip() for value in payload[key]),
                          "v0.4研究结论缺少支持、反证或限制。")
                for prior_id in payload.get("previous_conclusions", []):
                    prior = need(prior_id, "v04_conclusion")
                    check(prior_id != identity and prior["run_id"] == payload["run_id"], "v0.4研究结论的旧版本引用不一致。")
                for access_id in payload.get("result_access_records", []):
                    check(need(access_id, "v04_result_view")["run_id"] == payload["run_id"], "v0.4研究结论引用另一研究的查看记录。")
            elif kind == "v04_account_binding":
                state = account(payload.get("account_id")); strategy = need(payload.get("strategy_id"), "v04_strategy")
                check(identity == "v04-binding-" + digest(payload["account_id"]) and payload.get("mode") == state["mode"]
                      and strategy["definition"]["family_id"] == state["strategy_family_id"], "v0.4账户绑定与持久账本不一致。")
                genesis = next(documents.select("v04_account_event", account_id=payload["account_id"], sequence=0))
                check(payload.get("initial_cash") == genesis["state"]["cash"] and _config(execution_configuration(strategy["definition"])) == genesis["state"]["execution_config"], "v0.4账户初始配置与绑定策略不一致。")
                from .v04_corporate_policy import normalize_policy
                check(normalize_policy(payload.get("corporate_policy")) == genesis["state"].get("corporate_policy"),
                      "v0.4账户公司行为政策与开户声明不一致。")
                micro_mode = payload.get("micro_mode", "independent")
                check(micro_mode in {"independent", "linked"}, "v0.4账户宏观联动模式无效。")
                if micro_mode == "linked":
                    need(payload.get("macro_rule_id"), "v04_macro_rule")
                else:
                    check(payload.get("macro_rule_id") is None, "v0.4独立账户不能暗含宏观规则。")
            elif kind == "v04_activation":
                state = account(payload.get("account_id")); strategy = need(payload.get("strategy_id"), "v04_strategy")
                check(payload.get("action") in {"activate", "pause", "rollback"}
                      and strategy["definition"]["family_id"] == state["strategy_family_id"]
                      and isinstance(payload.get("reason"), str) and bool(payload["reason"].strip()), "v0.4版本启停事件缺少理由或跨策略家族。")
                check(date.fromisoformat(payload.get("effective_date")).isoformat() == payload["effective_date"], "v0.4版本生效日无效。")
                from .v04_inputs import timestamp
                timestamp(payload.get("registered_at"))
            elif kind == "v04_plan":
                version(payload["request"]["strategy_version"], payload["account_id"])
                version(payload["request"]["exit_version"], payload["account_id"])
                for order in payload["orders"]:
                    version(order["strategy_version"], payload["account_id"])
                    version(order["exit_version"], payload["account_id"])
            elif kind == "v04_backtest_session":
                state = account(payload.get("account_id"))
                check(identity == "v04-backtest-session-" + digest(payload["account_id"]) and state["mode"] == "historical_replay", "v0.4回测会话身份或模式不一致。")
                version(payload.get("strategy_version"), payload["account_id"])
                data = need("v04-dataset-" + payload.get("dataset_id", ""), "v04_dataset")
                from .v04_research import validate_study, backtest_dates
                validate_study(payload["study"], "backtest")
                if data.get("trading_calendar"):
                    backtest_dates(data["trading_calendar"], payload["study"])
            elif kind == "v04_factor_step":
                signature = payload.get("signature")
                check(isinstance(signature, dict) and payload.get("session_sha256") == digest(signature)
                      and identity == "v04-factor-step-" + digest([payload["session_sha256"], payload.get("date")]),
                      "v0.4因子检查点身份或输入指纹不一致。")
                need("v04-dataset-" + signature.get("dataset_id", ""), "v04_dataset")
                from .v04_strategy import normalize_factor
                from .v04_research import validate_study
                check(signature.get("factor") == normalize_factor(signature.get("factor")) and _sha256(signature.get("source_sha256")),
                      "v0.4因子检查点因子或源码身份不一致。")
                validate_study(signature.get("study"))
                check(signature["study"]["start_date"] <= payload["date"] <= signature["study"]["end_date"],
                      "v0.4因子检查点日期超出登记研究。")
            elif kind == "v04_backtest_step":
                session = need(payload.get("session_id"), "v04_backtest_session")
                check(identity == "v04-step-" + digest([session["account_id"], payload.get("date")]), "v0.4回测步骤身份不一致。")
                data = need("v04-dataset-" + session["dataset_id"], "v04_dataset")
                if data.get("trading_calendar"):
                    from .v04_research import backtest_dates
                    observed, decisions = backtest_dates(data["trading_calendar"], session["study"])
                    check(payload["date"] in observed, "v0.4回测步骤超出信号与执行观察范围。")
                    if payload.get("status") != "blocked_execution_unknown":
                        check(bool(payload.get("record")) == (payload["date"] in decisions), "v0.4回测末尾观察产生了新信号或漏掉登记信号日。")
                if payload.get("execution"):
                    check_result(payload["execution"])
                if payload.get("record"):
                    full_record = resolve_summary(root, payload["record"], payload.get("record_ref"))
                    if payload.get("status") == "blocked_execution_unknown":
                        check(full_record.get("status") == "blocked_execution_unknown"
                              and payload.get("valuation") is None and full_record.get("execution") == payload.get("execution")
                              and payload["execution"]["status"] == "partial_unknown", "v0.4受阻步骤与执行证据不一致。")
                    else:
                        prepared(full_record, session["account_id"])
                        need(full_record["publication"]["plan_id"], "v04_plan")
            elif kind == "v04_backtest_report_step":
                session = need(payload.get("session_id"), "v04_backtest_session")
                end = session["study"].get("execution_observation_end", session["study"]["end_date"])
                check(identity == "v04-report-step-" + digest([payload["session_id"], payload.get("date")])
                      and payload.get("dataset_id") == session["dataset_id"]
                      and session["study"]["start_date"] <= payload["date"] <= end,
                      "v0.4报告检查点与账户会话、资料或日期不一致。")
                if payload.get("record_ref"):
                    step = need("v04-step-" + digest([session["account_id"], payload["date"]]), "v04_backtest_step")
                    check(step.get("record_ref") == payload["record_ref"], "v0.4报告检查点绑定了其他逐日决定。")
            elif kind == "v04_layer_step":
                signature = payload.get("signature")
                check(isinstance(signature, dict) and payload.get("session_sha256") == digest(signature)
                      and identity == "v04-layer-step-" + digest([payload["session_sha256"], payload.get("date"), payload.get("layer_index"), payload.get("factor_version")])
                      and _sha256(signature.get("source_sha256")), "v0.4策略因子检查点身份或来源不一致。")
                need("v04-dataset-" + signature.get("dataset_id", ""), "v04_dataset")
                if signature.get("checkpoint_id") is not None:
                    session = need(signature["checkpoint_id"], "v04_backtest_session")
                    step = need("v04-step-" + digest([session["account_id"], payload["date"]]), "v04_backtest_step")
                    check(signature["dataset_id"] == session["dataset_id"] and signature["study"] == session["study"]
                          and step.get("record_ref") == payload.get("record_ref"), "v0.4策略因子检查点与原账户决定不一致。")
            elif kind == "v04_preparation":
                account(payload.get("account_id")); prepared(payload.get("prepared"), payload["account_id"], payload.get("prepared_ref"))
                if payload.get("session_id"):
                    need(payload["session_id"], "v04_backtest_session")
            elif kind == "v04_daily":
                account(payload.get("account_id")); prepared(payload, payload["account_id"])
                need(payload.get("strategy_id"), "v04_strategy"); need(payload.get("dataset_id"), "v04_dataset")
                if payload.get("macro_decision_id"):
                    decision = need(payload["macro_decision_id"], "v04_macro_decision")
                    binding = need("v04-binding-" + digest(payload["account_id"]), "v04_account_binding")
                    check(binding.get("micro_mode") == "linked" and decision["rule_id"] == binding["macro_rule_id"]
                          and decision["date"] == payload["date"] and decision["execution_mode"] == account(payload["account_id"])["mode"],
                          "v0.4每日宏观判断与账户固定规则或日期不一致。")
                if payload.get("publication") is None:
                    check(payload.get("status") == "late_computed_not_published", "v0.4无正式发布记录未明确标为迟到计算。")
                else:
                    plan = need(payload["publication"]["plan_id"], "v04_plan")
                    check(plan["account_id"] == payload["account_id"] and plan["signal_date"] == payload["date"], "v0.4每日记录引用其他账户或日期的计划。")
            elif kind == "v04_sample_validation":
                strategy = need(payload.get("strategy_id"), "v04_strategy"); need(payload.get("dataset_id"), "v04_dataset")
                check(payload.get("result", {}).get("strategy_version") == strategy["version"], "v0.4样例校验绑定的策略版本不一致。")
            elif kind == "v04_entitlement_registration":
                event = need(payload.get("account_event_id"), "v04_account_event")
                account(payload.get("account_id"))
                if "tax_lots" in payload:
                    from .v04_corporate import registration_from_events
                    journal = documents.history(payload["account_id"])
                    registrations = list(documents.select("v04_account_event", account_id=payload["account_id"],
                        event_type="corporate_event", stage="register", registration_id=identity))
                    registrations.extend(documents.select("v04_account_event", account_id=payload["account_id"],
                        event_type="corporate_event", stage="resolve_issue", registration_id=identity))
                    check(len(registrations) <= 1, "同一股权登记快照被重复入账。")
                    tip = payload.get("reconstruction_tip_event_id")
                    if tip is not None:
                        tip_event = need(tip, "v04_account_event")
                        check(tip_event["account_id"] == payload["account_id"], "股权登记重建末端属于另一账户。")
                        if registrations:
                            check(tip_event["sequence"] == registrations[0]["sequence"] - 1,
                                  "股权登记快照与实际入账前的账本末端不一致。")
                        journal = documents.history(payload["account_id"], through_sequence=tip_event["sequence"])
                    elif registrations:
                        journal = documents.history(payload["account_id"], through_sequence=registrations[0]["sequence"] - 1)
                    expected = registration_from_events(journal, payload["account_id"], payload["security_id"], payload["record_date"])
                    if tip is None:
                        expected.pop("reconstruction_tip_event_id")
                    check(all(payload.get(key) == value for key,value in expected.items()), "v0.4股权登记和税务批次不能由历史账本重建。")
                else:
                    expected_lots = [lot for lot in event["state"]["lots"] if lot["security_id"] == payload.get("security_id")]
                    check(event["account_id"] == payload["account_id"] and payload.get("lots") == expected_lots
                          and payload.get("quantity") == sum(lot["quantity"] for lot in expected_lots), "v0.4股权登记快照与对应账户事件不一致。")
                check(isinstance(payload.get("source_refs"), list) and bool(payload["source_refs"]), "v0.4股权登记缺少原始依据。")
            elif kind == "v04_result_view":
                need(payload.get("run_id"), "v04_run")
            elif kind == "v04_correction":
                if payload.get("account_id") is not None:
                    account(payload["account_id"])
                check(payload.get("new_publication_authorized") is False, "v0.4纠错记录不能授权新的过期信号。")
                scope = payload.get("scope")
                if scope is not None:
                    check(isinstance(scope, dict) and set(scope) == {"security_ids", "dates", "fields"}
                          and all(isinstance(values, list) and bool(values) and all(isinstance(item, str) and item.strip() for item in values)
                                  for values in scope.values()), "v0.4局部纠错范围必须明确证券、日期和字段。")
                    supported = {"open", "high", "low", "close", "volume", "amount", "adj_factor", "circ_mv", "circ_mv_unit",
                                 "suspended", "st", "delisting", "rule", "limit_up", "limit_down", "next_session"}
                    check(set(scope["fields"]) <= supported and all(date.fromisoformat(day).isoformat() == day for day in scope["dates"]),
                          "v0.4局部纠错范围包含无效字段或日期。")
                cancellation = payload.get("cancellation")
                if cancellation is not None:  # Previously stored single-account format.
                    snapshot(cancellation.get("account")); need(cancellation.get("event_id"), "v04_account_event")
                else:
                    targets = payload.get("cancellation_targets")
                    check(isinstance(targets, list), "v0.4纠错记录缺少明确取消范围。")
                    target_accounts = set()
                    for target in targets:
                        account(target["account_id"])
                        check(target["account_id"] not in target_accounts and isinstance(target.get("order_ids"), list)
                              and bool(target["order_ids"]) and len(set(target["order_ids"])) == len(target["order_ids"]), "v0.4纠错账户或指令重复。")
                        target_accounts.add(target["account_id"])
                        known_orders = {order["order_id"] for plan in documents.select("v04_plan", account_id=target["account_id"]) for order in plan["orders"]}
                        check(set(target["order_ids"]) <= known_orders, "v0.4纠错取消范围引用不存在的账户指令。")
                for affected in [*payload.get("affected_ids", []), *([payload["replacement_id"]] if payload.get("replacement_id") else [])]:
                    check(db.execute("SELECT 1 FROM documents WHERE id=?", (affected,)).fetchone() is not None, "v0.4纠错引用的原件或修正件缺失。")
                if payload.get("impact") is not None:
                    impact = payload["impact"]
                    check(impact.get("changed_ids") == payload["affected_ids"] and set(payload["affected_ids"]) <= set(impact.get("affected_ids", [])), "v0.4纠错影响记录丢失原始范围。")
                    for affected in impact["affected_ids"]:
                        check(db.execute("SELECT 1 FROM documents WHERE id=?", (affected,)).fetchone() is not None, "v0.4纠错影响记录引用缺失原件。")
            elif kind == "v04_correction_applied":
                correction = need(payload.get("correction_id"), "v04_correction")
                check(identity == payload["correction_id"] + "-applied" and payload.get("status") == "applied"
                      and isinstance(payload.get("cancellations"), list), "v0.4纠错落实记录身份或状态无效。")
                expected = {target["account_id"]: target["order_ids"] for target in correction.get("cancellation_targets", [])}
                check(len(payload["cancellations"]) == len(expected), "v0.4纠错落实回执数量与指定账户不一致。")
                seen = set()
                for cancellation in payload["cancellations"]:
                    snapshot(cancellation.get("account")); event = need(cancellation.get("event_id"), "v04_account_event")
                    target = event["account_id"]
                    check(target not in seen and target in expected and event["event_type"] == "orders_invalidated"
                          and event["business_event_id"] == payload["correction_id"] and cancellation.get("status") == "invalidated"
                          and cancellation.get("order_ids") == expected[target] == event["details"]["order_ids"], "v0.4纠错落实回执与指定指令或权威事件不一致。")
                    seen.add(target)
            elif kind == "v04_schedule":
                state = account(payload.get("account_id"))
                check(state["mode"] == "live" and type(payload.get("enabled")) is bool
                      and isinstance(payload.get("source_family"), str) and bool(payload["source_family"].strip())
                      and payload.get("automatic_download") is bool(payload.get("update_config_id")) and payload.get("automatic_source_switch") is False,
                      "v0.4自动计划的账户、来源或授权边界无效。")
                if payload.get("update_config_id"):
                    config = need(payload["update_config_id"], "v04_update_config")
                    check(config["definition"]["source_family"] == payload["source_family"], "v0.4自动更新配置与固定来源不同。")
                check(str(uuid.UUID(payload.get("instance_id"))) == payload["instance_id"]
                      and date.fromisoformat(payload.get("start_date")).isoformat() == payload["start_date"], "v0.4自动计划实例或起始日无效。")
                if "end_date" in payload:
                    check(date.fromisoformat(payload["end_date"]).isoformat() == payload["end_date"]
                          and payload["start_date"] <= payload["end_date"], "v0.4自动计划截止日期无效。")
                if "signal_end_date" in payload:
                    check(date.fromisoformat(payload["signal_end_date"]).isoformat() == payload["signal_end_date"]
                          and isinstance(payload.get("end_date"), str)
                          and payload["start_date"] <= payload["signal_end_date"] <= payload["end_date"],
                          "v0.4自动计划最后生成新计划日无效。")
                if payload.get("previous_event_id"):
                    prior = need(payload["previous_event_id"], "v04_schedule")
                    check(prior["account_id"] == payload["account_id"] and prior["sequence"] + 1 == payload["sequence"], "v0.4自动计划启停事件链断裂。")
                else:
                    check(payload.get("sequence") == 0, "v0.4自动计划缺少初始启用记录。")
            elif kind == "v04_schedule_dispatch":
                schedule = need(payload.get("schedule_id"), "v04_schedule")
                if schedule.get("end_date") is not None:
                    check(isinstance(payload.get("date"), str)
                          and schedule["start_date"] <= payload["date"] <= schedule["end_date"],
                          "v0.4自动派发日期超出已确认的起止范围。")
                if schedule.get("signal_end_date") is not None and (payload.get("task_kind") == "v04_daily"
                        or (payload.get("task_kind") == "v04_update" and payload.get("payload", {}).get("purpose") == "signal")):
                    check(payload["date"] <= schedule["signal_end_date"], "v0.4自动派发日期超过最后生成新计划日。")
                if payload.get("task_kind") == "v04_update":
                    request = payload.get("payload", {})
                    config = need(request.get("config_id"), "v04_update_config")
                    check(schedule.get("update_config_id") == request["config_id"] and payload.get("account_id") == schedule["account_id"]
                        and payload.get("date") == request.get("date") and request.get("purpose") in {"signal", "opening"}
                        and payload.get("dataset_id") is None and payload.get("task_key") == identity
                        and config["definition"]["source_family"] == schedule["source_family"], "v0.4自动更新派发与明确授权不一致。")
                    task = db.execute("SELECT kind,payload FROM tasks WHERE idempotency_key=?", (payload["task_key"],)).fetchone()
                    if task:
                        check(task[0] == "v04_update" and _decode(task[1]) == request, "v0.4自动更新派发与任务队列不一致。")
                    continue
                data = need(payload.get("dataset_id"), "v04_dataset")
                check(payload.get("account_id") == schedule["account_id"] and payload.get("task_kind") in {"v04_daily", "v04_execute"}
                      and payload.get("task_key") == identity and data["evidence_kind"] == "recorded", "v0.4自动派发记录归属或输入证据无效。")
                request = payload.get("payload", {})
                check(request.get("account_id") == payload["account_id"] and request.get("dataset_id") == payload["dataset_id"]
                      and request.get("date") == payload.get("date"), "v0.4自动派发内容与冻结选择不一致。")
                if request.get("macro_source_id") is not None:
                    need(request["macro_source_id"], "v04_macro_source")
                task = db.execute("SELECT kind,payload FROM tasks WHERE idempotency_key=?", (payload["task_key"],)).fetchone()
                if task:
                    check(task[0] == payload["task_kind"] and _decode(task[1]) == request, "v0.4自动派发记录与任务队列不一致。")
            elif kind == "v04_schedule_alert":
                schedule = need(payload.get("schedule_id"), "v04_schedule")
                check(payload.get("account_id") == schedule["account_id"] and payload.get("in_app_persisted") is True, "v0.4调度提醒归属不一致。")
            elif kind == "v04_notification_attempt":
                need(payload.get("alert_id"), "v04_schedule_alert")
                check(payload.get("delivery_confirmed") is False and payload.get("status") in {"unavailable", "request_failed", "request_accepted_delivery_unknown"}, "v0.4通知尝试不能冒充已送达确认。")
                if "native_notification" in payload or "notification_error" in payload:
                    report = payload.get("native_notification")
                    if report is not None:
                        from .native_notifications import validate_report
                        validate_report(report, action="send", request_id="v04-notification-" + digest(payload["alert_id"]))
                        check(payload["status"] == ("request_accepted_delivery_unknown" if report["request_accepted"] else "request_failed")
                              and payload.get("return_code") == 0 and payload.get("notification_error") is None,
                              "通知系统回执与派发结果矛盾。")
                    else:
                        check(payload["status"] in {"unavailable", "request_failed"} and payload.get("notification_error") in {
                            "platform_unsupported", "helper_unavailable", "helper_signature_invalid", "helper_signature_unavailable",
                            "helper_launch_failed", "helper_timeout", "helper_report_invalid"}, "缺少系统回执的通知不能标为请求成功。")
                if payload.get("dispatch_id"):
                    check(need(payload["dispatch_id"], "v04_notification_dispatch")["alert_id"] == payload["alert_id"], "v0.4通知回执与派发占位归属不一致。")
            elif kind == "v04_notification_dispatch":
                need(payload.get("alert_id"), "v04_schedule_alert")
                check(payload.get("delivery_confirmed") is False and payload.get("status") == "dispatch_claimed_delivery_unknown"
                      and identity == "v04-notification-dispatch-" + digest(payload["alert_id"]), "v0.4通知派发占位不能冒充已送达。")
            elif kind == "v04_opening":
                check_result(payload)
                event = need(payload.get("event_id"), "v04_account_event")
                check(event["event_type"] == "opening_execution" and payload.get("fills") == event["details"]["fills"]
                      and payload.get("outcomes") == event["details"]["outcomes"] and payload.get("execute_date") == event["details"]["execute_date"],
                      "v0.4开盘结果与权威成交事件不一致。")
            elif kind == "v04_run":
                check(payload.get("type") in {"backtest", "compare", "factor", "macro"}, "v0.4研究类型无法核验。")
                if payload["type"] != "macro":
                    need(payload.get("dataset_id"), "v04_dataset")
                if payload["type"] in {"backtest", "compare"}:
                    strategy = need(payload.get("strategy_id"), "v04_strategy")
                    if payload["type"] == "backtest":
                        check(payload["result"].get("strategy_version") == strategy["version"], "v0.4回测结果与登记策略不一致。")
                request = payload.get("request")
                check(isinstance(request, dict) and request.get("type") == payload["type"]
                      and request.get("strategy_id") == payload.get("strategy_id") and request.get("dataset_id") == payload.get("dataset_id"), "v0.4研究结果与原始请求不一致。")
                for strategy_id in request.get("variant_strategy_ids", []):
                    need(strategy_id, "v04_strategy")
                check_result(payload.get("result"), payload.get("dataset_id"))
                check(payload.get("automatic_adoption") is False and payload.get("status") == payload["result"].get("status"), "v0.4研究状态或自动启用边界不一致。")
                _build_manifest(payload.get("provenance"))
        for state in accounts.values():
            for lot in state["lots"]:
                version(lot["strategy_version"], state["account_id"]); version(lot["exit_version"], state["account_id"])
        return datasets, portable_files
    except MigrationError:
        raise
    except (ResearchBlocked, KeyError, TypeError, ValueError, StopIteration):
        raise MigrationError("v0.4执行记录或研究引用无法核验。") from None


def _validate_db(path, root=None):
    root = Path(root) if root is not None else Path(path).parent
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        schema = db.execute("SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall()
        expected_schema = {
            ("table", "meta"): "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
            ("table", "documents"): "CREATE TABLE documents (id TEXT PRIMARY KEY, kind TEXT NOT NULL, created_at TEXT NOT NULL, payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL)",
            ("index", "documents_kind"): "CREATE INDEX documents_kind ON documents(kind, created_at)",
            ("table", "files"): "CREATE TABLE files (path TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES documents(id), size INTEGER NOT NULL CHECK(size >= 0), sha256 TEXT NOT NULL)",
            ("table", "tasks"): "CREATE TABLE tasks (id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE, status TEXT NOT NULL, progress REAL NOT NULL DEFAULT 0, message TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, started_at TEXT, heartbeat TEXT, worker_id TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0, result TEXT, error TEXT)",
        }
        if {(kind, name) for kind, name, _ in schema} != set(expected_schema):
            raise MigrationError("数据包数据库包含未知表、视图或触发器。")
        # This format has no registered upgrade path. Check the full frozen v1
        # schema, including NOT NULL, defaults, uniqueness, checks and FKs.
        for kind, name, sql in schema:
            if re.sub(r"\s+", "", sql).lower() != re.sub(r"\s+", "", expected_schema[kind, name]).lower():
                raise MigrationError("数据包表结构不符合当前版本。")
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchall():
            raise MigrationError("数据库结构或文件引用损坏。")
        row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if not row or _decode(row[0]) != SCHEMA_VERSION:
            raise MigrationError("数据格式版本不支持；原工作区未改变。")
        meta = {}
        for key, raw in db.execute("SELECT key,value FROM meta"):
            if len(raw) > MAX_RECORD:
                raise MigrationError("数据库记录超过安全读取上限。")
            meta[key] = _decode(raw)
            if key in SAFE_META:
                _no_credentials(meta[key])
        settings = meta.get("settings")
        if not isinstance(settings, dict):
            raise MigrationError("工作区缺少设置。")
        kinds = dict(db.execute("SELECT id,kind FROM documents"))
        def reference(identity, kind):
            if not isinstance(identity, str) or kinds.get(identity) != kind:
                raise MigrationError("历史版本引用缺失或类型不一致。")
        def references(values, kind):
            if not isinstance(values, list):
                raise MigrationError("历史版本引用列表无效。")
            for identity in values:
                reference(identity, kind)
        def collection_references(value, *, top_level=False):
            # An early blocked daily task has no snapshot/report, but its raw
            # collection is still a durable referenced artifact. Job/progress
            # fields describe execution state and are not document identities.
            if top_level and value.get("collection_id") not in (None, ""):
                reference(value["collection_id"], "data_collection")
            update = value.get("data_update")
            if update is not None:
                if not isinstance(update, dict):
                    raise MigrationError("每日原始更新记录格式无效。")
                if update.get("collection_id") not in (None, ""):
                    reference(update["collection_id"], "data_collection")
        def plan_references(plan):
            if not isinstance(plan, dict):
                raise MigrationError("每日研究计划格式无效。")
            reference(plan.get("baseline_strategy_id"), "strategy")
            references(plan.get("candidate_strategy_ids"), "strategy")
        if meta.get("active_strategy_id") is not None:
            reference(meta["active_strategy_id"], "strategy")
        if meta.get("daily_start_date") is not None:
            start = meta["daily_start_date"]
            if not isinstance(start, str) or date.fromisoformat(start).isoformat() != start:
                raise MigrationError("每日补跑起点不是明确的日期。")
        if settings.get("daily_plan") is not None:
            plan_references(settings["daily_plan"])
        if settings.get("daily_snapshot_id") is not None:
            reference(settings["daily_snapshot_id"], "snapshot")
        snapshots, collections, details, evidence_sources, daily_inputs = {}, {}, {}, {}, {}
        from .v04_document_graph import DocumentGraph
        v04_documents = DocumentGraph(db, decode=_decode)
        def detail_references(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    if key == "detail_refs":
                        if not isinstance(child, dict):
                            raise MigrationError("研究明细引用格式无效。")
                        detail_id = child.get("detail_id")
                        reference(detail_id, "research_detail")
                        row = db.execute("SELECT payload FROM documents WHERE id=?", (detail_id,)).fetchone()
                        if _decode(row[0]) != child:
                            raise MigrationError("研究结果明细引用与已登记内容不一致。")
                    else:
                        detail_references(child)
            elif isinstance(value, list):
                for child in value:
                    detail_references(child)
        for identity, kind, raw, sha in db.execute("SELECT id,kind,payload,payload_sha256 FROM documents"):
            if not isinstance(raw, str) or len(raw) > MAX_RECORD or not _sha256(sha) or hashlib.sha256(raw.encode()).hexdigest() != sha:
                raise MigrationError("数据库版本内容校验失败。")
            payload = _decode(raw)
            if not isinstance(payload, dict):
                raise MigrationError("版本内容必须是对象。")
            physical_payload = payload
            try:
                reject_misplaced_envelope(kind, payload)
                if kind == "v04_plan":
                    payload = decode_plan(payload)
                else:
                    payload = decode_account(db, kind, payload, identity)
            except (PlanStorageError, AccountStorageError):
                raise MigrationError("业务记录存储正文校验失败。") from None
            _no_credentials(payload)
            if kind.startswith("v04_"):
                v04_documents.register(identity, kind, physical_payload if kind == COMPONENT_KIND else payload)
                detail_references(payload)
            if kind in {"run", "rolling_trial", "scope_coverage"}:
                detail_references(payload)
            if kind == "scope_coverage":
                if (payload.get("schema_version") != "lqw-scope-coverage-document-v1"
                        or payload.get("qualification_granted") is not False
                        or identity != "scope-coverage-" + hashlib.sha256(canonical(payload).encode()).hexdigest()
                        or not isinstance(payload.get("detail_refs"), dict)
                        or not isinstance(payload.get("source_files"), list) or not payload["source_files"]):
                    raise MigrationError("历史范围报告身份、明细或资格边界无效。")
                for source_file in payload["source_files"]:
                    if not isinstance(source_file, dict):
                        raise MigrationError("历史范围来源引用无效。")
                    reference(source_file.get("id"), "evidence_source")
                    source_value = _decode(db.execute("SELECT payload FROM documents WHERE id=?", (source_file["id"],)).fetchone()[0])
                    if any(source_file.get(key) != source_value.get(key) for key in ("sha256", "bytes")):
                        raise MigrationError("历史范围来源与文件登记不一致。")
            if kind == "snapshot":
                if not _sha256(identity) or payload.get("snapshot_id") != identity:
                    raise MigrationError("快照版本身份与文件身份不一致。")
                snapshots[identity] = payload
                source = payload.get("source") or {}
                if payload.get("evidence") == "research_model":
                    from .daily_contract import checked_contract
                    checked_contract(payload.get("daily_research"))
                    reference(source.get("daily_input_id"), "daily_input")
                    if source.get("input_kind") != "lqw-multiyear-inputs-v1":
                        reference(source.get("collection_id"), "data_collection")
                if source.get("evidence_pack_id") is not None:
                    reference(source["evidence_pack_id"], "evidence_pack")
                    if source.get("source_review_id") is not None:
                        reference(source["source_review_id"], "evidence_review")
                    references(source.get("collection_ids"), "data_collection")
            elif kind == "daily_input":
                manifest_id = payload.get("manifest_id")
                multi = payload.get("schema_version") == "lqw-multiyear-inputs-v1"
                prefix = "multiyear-input-" if multi else "daily-input-"
                if not _sha256(manifest_id) or identity != prefix + manifest_id or payload.get("schema_version") not in {"lqw-daily-inputs-v1", "lqw-multiyear-inputs-v1"}:
                    raise MigrationError("日频研究输入身份不一致。")
                daily_inputs[identity] = payload
            elif kind == "daily_quality":
                reference(payload.get("snapshot_id"), "snapshot")
                if not str(payload.get("daily_input_id", "")).startswith("multiyear-input-"):
                    reference(payload.get("collection_id"), "data_collection")
                reference(payload.get("daily_input_id"), "daily_input")
                if identity != "daily-quality-" + hashlib.sha256(canonical(payload.get("report")).encode()).hexdigest():
                    raise MigrationError("日频质量报告身份不一致。")
            elif kind == "data_collection":
                manifest_id = payload.get("manifest_id")
                if not _sha256(manifest_id) or identity != "collection-" + manifest_id or payload.get("evidence") != "real_unverified":
                    raise MigrationError("原始集合身份或证据级别不正确。")
                if "recorded_response_import" in payload:
                    recorded = payload["recorded_response_import"]
                    if not isinstance(recorded, dict) or recorded.get("original_collection_id") == identity:
                        raise MigrationError("离线回放的原始集合来源无效。")
                    reference(recorded.get("original_collection_id"), "data_collection")
                collections[identity] = payload
            elif kind == "research_detail":
                manifest_id = payload.get("manifest_id")
                if not _sha256(manifest_id) or identity != "detail-" + manifest_id or payload.get("detail_id") != identity:
                    raise MigrationError("研究明细身份无效。")
                details[identity] = payload
            elif kind == "evidence_source":
                source_sha = payload.get("sha256")
                if set(payload) != {"sha256", "path", "bytes"} or not _sha256(source_sha) or identity != "evidence-source-" + source_sha or payload["path"] != f"evidence-sources/{source_sha}.bin" or type(payload["bytes"]) is not int or not 0 <= payload["bytes"] <= 2 * 1024**3:
                    raise MigrationError("来源文件身份、路径或体积无效。")
                evidence_sources[identity] = payload
            elif kind == "evidence_pack":
                from .normalization import evidence_pack_identity, evidence_facts_hash, evidence_vendor_code_mappings, evidence_raw_scope_exclusions, checked_evidence_scope, NormalizationError
                pack = payload.get("pack")
                if not isinstance(pack, dict) or payload.get("schema_version") != "lqw-evidence-pack-document-v1" or evidence_pack_identity(pack) != identity or payload.get("pack_sha256") != hashlib.sha256(canonical(pack).encode()).hexdigest() or payload.get("facts_sha256") != evidence_facts_hash(pack):
                    raise MigrationError("证据包内容与身份不一致。")
                try:
                    vendor_mappings = evidence_vendor_code_mappings(pack)
                    scope_exclusions = evidence_raw_scope_exclusions(pack)
                    checked_evidence_scope(pack)
                except NormalizationError:
                    raise MigrationError("证据包供应商代码映射或范围外证明合同无效。") from None
                for mapping in [*vendor_mappings, *scope_exclusions]:
                    references(mapping["collection_ids"], "data_collection")
                source_rows = pack.get("sources")
                if not isinstance(source_rows, list) or any(not isinstance(item, dict) or not _sha256(item.get("sha256")) for item in source_rows):
                    raise MigrationError("证据包来源清单无效。")
                source_ids = sorted({"evidence-source-" + item["sha256"] for item in source_rows})
                if payload.get("source_ids") != source_ids:
                    raise MigrationError("证据包来源引用不闭合。")
                references(source_ids, "evidence_source")
                for item in source_rows:
                    owner = "evidence-source-" + item["sha256"]
                    source_payload = _decode(db.execute("SELECT payload FROM documents WHERE id=?", (owner,)).fetchone()[0])
                    if item.get("path") != source_payload.get("path") or item.get("bytes") != source_payload.get("bytes"):
                        raise MigrationError("证据包来源与文件登记不一致。")
            elif kind == "evidence_review":
                reference(payload.get("evidence_pack_id"), "evidence_pack")
                pack_doc = _decode(db.execute("SELECT payload FROM documents WHERE id=?", (payload["evidence_pack_id"],)).fetchone()[0])
                if payload.get("review_record_id") != identity or any(payload.get(field) != pack_doc.get(field) for field in ("pack_sha256", "facts_sha256")):
                    raise MigrationError("历史人工审查与对应来源包不一致。")
            elif kind == "normalization":
                report = payload.get("report")
                if not isinstance(report, dict):
                    raise MigrationError("资料整理报告格式无效。")
                references(report.get("input_collection_ids"), "data_collection")
                if report.get("evidence_pack_id") is not None:
                    reference(report["evidence_pack_id"], "evidence_pack")
                review_id = report.get("local_source_review", {}).get("review_record_id")
                if review_id is not None:
                    reference(review_id, "evidence_review")
                if payload.get("snapshot_id") is not None:
                    reference(payload["snapshot_id"], "snapshot")
                    if payload.get("status") != "completed":
                        raise MigrationError("未完成的核验不应引用成功快照。")
            elif kind == "run":
                run_kind = payload.get("run_kind")
                if run_kind in {"backtest", "macro_compare", "replay"}:
                    reference(payload.get("strategy_id"), "strategy")
                    reference(payload.get("snapshot_id"), "snapshot")
                    if run_kind == "macro_compare":
                        reference(payload.get("macro_version_id"), "macro")
                    if run_kind == "replay":
                        reference(payload.get("original_run_id"), "run")
                elif run_kind == "research":
                    reference(payload.get("baseline_run_id"), "run")
                    candidates = payload.get("candidate_run_ids")
                    if not isinstance(candidates, list) or not candidates:
                        raise MigrationError("统计研究缺少候选版本引用。")
                    for candidate in candidates:
                        reference(candidate, "run")
                elif run_kind in {"rolling", "labels"}:
                    reference(payload.get("snapshot_id"), "snapshot")
                else:
                    raise MigrationError("研究结果类型无法核验。")
            if kind == "strategy":
                for field, target_kind in (("parent_id", "strategy"), ("candidate_id", "candidate"), ("draft_id", "draft")):
                    if payload.get(field) is not None:
                        reference(payload[field], target_kind)
            if kind == "ai_preview":
                if payload.get("purpose") == "synthetic_explanation":
                    reference(payload.get("run_id"), "run")
                elif payload.get("purpose") != "strategy_draft":
                    raise MigrationError("AI 预览用途无法核验。")
            if kind in {"draft", "ai_explanation"}:
                if payload.get("preview_id") is not None:
                    reference(payload["preview_id"], "ai_preview")
                if payload.get("parent_draft_id") is not None:
                    reference(payload["parent_draft_id"], "draft")
                if kind == "ai_explanation":
                    reference(payload.get("run_id"), "run")
            if kind == "rolling_trial":
                reference(payload.get("snapshot_id"), "snapshot")
                task_id = payload.get("task_id")
                task = db.execute("SELECT kind,payload FROM tasks WHERE id=?", (task_id,)).fetchone() if isinstance(task_id, str) else None
                if task is None or task[0] != "rolling":
                    raise MigrationError("滚动子试验缺少原任务。")
                protocol = _decode(task[1]).get("protocol")
                if hashlib.sha256(canonical(protocol).encode()).hexdigest() != payload.get("submitted_protocol_sha256") or payload.get("protocol_sha256") != payload.get("attempt", {}).get("protocol_sha256"):
                    raise MigrationError("滚动子试验与原协议不一致。")
            if kind in {"run", "candidate", "daily_report"} and payload.get("daily_plan_id") is not None:
                reference(payload["daily_plan_id"], "daily_plan")
            if kind == "candidate":
                for field, target_kind in (("strategy_id", "strategy"), ("run_id", "run"), ("baseline_run_id", "run"), ("snapshot_id", "snapshot")):
                    if payload.get(field) is not None:
                        reference(payload[field], target_kind)
            if kind == "daily_plan":
                reference(payload.get("snapshot_id"), "snapshot")
                plan_references(payload.get("plan"))
                collection_references(payload)
            if kind == "daily_report":
                reference(payload.get("snapshot_id"), "snapshot")
                collection_references(payload)
                references(payload.get("run_ids"), "run")
                references(payload.get("candidate_ids"), "candidate")
                for observation in payload.get("observations", []):
                    reference(observation.get("strategy_id"), "strategy")
                    reference(observation.get("run_id"), "run")
        v04_datasets, v04_portable_files = _validate_v04_documents(db, v04_documents, root)
        for task_kind, status, payload, result, error in db.execute("SELECT kind,status,payload,result,error FROM tasks"):
            for raw in (payload, result, error):
                if raw is not None:
                    if not isinstance(raw, str) or len(raw) > MAX_RECORD:
                        raise MigrationError("任务记录超过安全读取上限。")
                    _no_credentials(_decode(raw))
            task_body = _decode(payload)
            if task_kind == "ai":
                reference(task_body.get("preview_id"), "ai_preview")
            result_value = _decode(result) if result is not None else None
            result_kinds = {"backtest": "run", "macro_compare": "run", "research": "run", "replay": "run", "rolling": "run", "labels": "run", "probe": "capability", "data_sample": "data_sample", "daily": "daily_report", "normalize": "normalization", "evidence_import": "evidence_pack"}
            result_kinds.update(v04_research="v04_run", v04_daily="v04_daily", v04_execute="v04_opening")
            if task_kind in {"v04_research", "v04_daily", "v04_execute"}:
                if task_body.get("type") != "macro":
                    reference(task_body.get("dataset_id"), "v04_dataset")
                if task_body.get("strategy_id") is not None:
                    reference(task_body["strategy_id"], "v04_strategy")
                for strategy_id in task_body.get("variant_strategy_ids", []):
                    reference(strategy_id, "v04_strategy")
                if task_body.get("macro_source_id") is not None:
                    reference(task_body["macro_source_id"], "v04_macro_source")
            if isinstance(result_value, dict):
                if task_kind in result_kinds and result_value.get("id") is not None:
                    reference(result_value["id"], result_kinds[task_kind])
                if task_kind == "demo" and status == "succeeded":
                    reference(result_value.get("snapshot_id"), "snapshot")
                    references(result_value.get("strategy_ids"), "strategy")
                if task_kind == "data_collect" and result_value.get("collection_id") is not None:
                    reference(result_value["collection_id"], "data_collection")
                if task_kind == "daily":
                    collection_references(result_value, top_level=True)
                if task_kind == "daily_research" and status == "succeeded":
                    reference(result_value.get("snapshot_id"), "snapshot")
                    reference(result_value.get("quality_id"), "daily_quality")
                    reference(result_value.get("daily_input_id"), "daily_input")
                if task_kind == "ai" and result_value.get("id") is not None:
                    expected_kind = "draft" if result_value.get("purpose") == "strategy_draft" else "ai_explanation"
                    reference(result_value["id"], expected_kind)
        files = []
        for path, owner, size, sha in db.execute("SELECT path,owner_id,size,sha256 FROM files ORDER BY path"):
            _safe_name(path)
            valid_owner = (owner in snapshots and path.startswith(f"snapshots/{owner}/")) or (owner in collections and path.startswith(f"collections/{collections[owner]['manifest_id']}/")) or (owner in details and path.startswith(f"research-details/{details[owner]['manifest_id']}/")) or (owner in evidence_sources and path == evidence_sources[owner]["path"])
            valid_owner = valid_owner or (owner in daily_inputs and path.startswith(f"daily-inputs/{daily_inputs[owner]['manifest_id']}/"))
            valid_owner = valid_owner or (owner in v04_datasets and path == v04_datasets[owner]["data_file"] and sha == v04_datasets[owner]["file_sha256"])
            valid_owner = valid_owner or v04_portable_files.get(owner, {}).get(path) == {"path": path, "owner_id": owner, "size": size, "sha256": sha}
            if not valid_owner or type(size) is not int or size < 0 or not _sha256(sha):
                raise MigrationError("数据库外部文件归属无效。")
            files.append({"path": path, "owner_id": owner, "size": size, "sha256": sha})
        return files, snapshots, collections, details, evidence_sources, daily_inputs, v04_datasets, v04_portable_files


def _snapshot_hash(root, identity, manifest, registered):
    """Reproduce data._normalise's canonical hash with bounded Arrow batches."""
    import pyarrow.parquet as pq
    from .data import SCHEMA_VERSION as SNAPSHOT_SCHEMA
    metadata = manifest.get("metadata")
    if manifest.get("schema_version") != SNAPSHOT_SCHEMA or manifest.get("id") != identity or not isinstance(metadata, dict) or set(metadata) & {"bars", "benchmark", "id"}:
        raise MigrationError("快照清单版本或身份不符。")
    if metadata.get("schema_version") != SNAPSHOT_SCHEMA or metadata.get("evidence") not in {"synthetic", "real_unverified", "verified", "research_model"}:
        raise MigrationError("快照证据级别或版本无效。")
    _no_credentials(metadata)
    entries = manifest.get("files")
    if not isinstance(entries, list) or len(entries) > MAX_FILES:
        raise MigrationError("快照文件清单无效。")
    tables, seen = {"bars": [], "benchmark": []}, set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise MigrationError("快照文件清单无效。")
        relative = _safe_name(entry.get("path"))
        match = re.fullmatch(r"(bars|benchmark)/year=(\d{4})/part-(\d+)\.parquet", relative)
        if not match or relative in seen or entry.get("table") != match[1] or type(entry.get("rows")) is not int or entry["rows"] < 1:
            raise MigrationError("快照分区或行数无效。")
        seen.add(relative)
        full = f"snapshots/{identity}/{relative}"
        if full not in registered or (entry.get("bytes"), entry.get("sha256")) != (registered[full]["size"], registered[full]["sha256"]):
            raise MigrationError("快照清单与文件登记不闭合。")
        path = _local_file(root, full)
        # Arrow loads the footer before iterating rows. Bound it separately so
        # a forged metadata section cannot allocate the full archive in RAM.
        with path.open("rb") as stream:
            if path.stat().st_size < 12:
                raise MigrationError("Parquet 文件截断。")
            stream.seek(-8, os.SEEK_END)
            footer = stream.read(8)
        footer_size = int.from_bytes(footer[:4], "little")
        if footer[4:] != b"PAR1" or footer_size > MAX_MANIFEST or footer_size + 12 > path.stat().st_size:
            raise MigrationError("Parquet 元数据体积或文件尾无效。")
        parquet = pq.ParquetFile(path)
        if parquet.metadata.num_rows != entry["rows"] or len(parquet.schema_arrow.names) != len(set(parquet.schema_arrow.names)):
            raise MigrationError("Parquet 行数或字段与清单不符。")
        for index in range(parquet.num_row_groups):
            group = parquet.metadata.row_group(index)
            if group.total_byte_size > MAX_ROW_GROUP or sum(group.column(i).total_uncompressed_size for i in range(group.num_columns)) > MAX_ROW_GROUP:
                raise MigrationError("Parquet 单组解压体积超过安全上限。")
        tables[match[1]].append((relative, path, match[2], parquet.schema_arrow.names))
    expected = {f"snapshots/{identity}/{name}" for name in seen} | {f"snapshots/{identity}/manifest.json"}
    if expected != set(registered):
        raise MigrationError("快照文档、清单与文件登记不闭合。")
    result = hashlib.sha256()
    def emit(value):
        result.update(canonical(value).encode())
    result.update(b"{")
    for index, key in enumerate(sorted([*metadata, "bars", "benchmark"])):
        if index:
            result.update(b",")
        emit(key)
        result.update(b":")
        if key not in tables:
            emit(metadata[key])
            continue
        partitions = sorted(tables[key])
        fields = sorted({field for _, _, _, names in partitions for field in names})
        if any(sorted(names) != fields for _, _, _, names in partitions):
            raise MigrationError("Parquet 分区字段不一致。")
        result.update(b"[")
        previous, count = None, 0
        for _, path, year, _ in partitions:
            for batch in pq.ParquetFile(path).iter_batches(batch_size=4096, use_threads=False):
                for row in batch.to_pylist():
                    day, security = row.get("date"), row.get("security_id", "")
                    if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or day[:4] != year or not isinstance(security, str):
                        raise MigrationError("快照行的日期、分区或证券标识无效。")
                    date.fromisoformat(day)
                    order = (day, security)
                    if previous is not None and order < previous:
                        raise MigrationError("快照行未按内容身份规定的顺序保存。")
                    previous = order
                    if count:
                        result.update(b",")
                    emit(row)
                    count += 1
        result.update(b"]")
    result.update(b"}")
    if result.hexdigest() != identity:
        raise MigrationError("快照内容哈希与版本身份不一致。")
    return metadata


def _validate_workspace(root, database):
    files, snapshots, collections, details, evidence_sources, daily_inputs, v04_datasets, v04_portable_files = _validate_db(database, root)
    if len(files) + 2 > MAX_FILES:
        raise MigrationError("工作区文件数量超过迁移上限。")
    grouped = {identity: {} for identity in [*snapshots, *collections, *details, *evidence_sources, *daily_inputs, *v04_datasets, *v04_portable_files]}
    total = database.stat().st_size
    for entry in files:
        total += entry["size"]
        if total > MAX_EXPANDED:
            raise MigrationError("工作区超过迁移体积上限。")
        path = _local_file(root, entry["path"])
        if path.stat().st_size != entry["size"] or _hash(path) != entry["sha256"]:
            raise MigrationError("快照文件缺失或发生改变。")
        if entry["path"].startswith(V04_FILE_PREFIXES):
            _portable_v04_content(path)
        grouped[entry["owner_id"]][entry["path"]] = entry
    for identity, payload in snapshots.items():
        name = f"snapshots/{identity}/manifest.json"
        if name not in grouped[identity] or grouped[identity][name]["size"] > MAX_MANIFEST:
            raise MigrationError("快照缺少已登记的有效清单。")
        manifest = _decode(_local_file(root, name).read_bytes())
        if not isinstance(manifest, dict):
            raise MigrationError("快照清单必须是对象。")
        metadata = _snapshot_hash(root, identity, manifest, grouped[identity])
        if any(payload.get(key) != metadata.get(key) for key in SNAPSHOT_METADATA):
            raise MigrationError("快照数据库元数据与文件清单不一致。")
    for identity, payload in collections.items():
        from .ingestion import validate_collection, MAX_MANIFEST as COLLECTION_MAX_MANIFEST
        manifest_id = payload["manifest_id"]
        name = f"collections/{manifest_id}/manifest.json"
        if name not in grouped[identity] or grouped[identity][name]["size"] > COLLECTION_MAX_MANIFEST:
            raise MigrationError("原始集合缺少有效清单。")
        manifest = validate_collection(root, manifest_id)
        expected_payload = {"manifest_id": manifest_id, **manifest["metadata"], "files": manifest["files"], "format": manifest["format"]}
        if payload != expected_payload:
            raise MigrationError("原始集合数据库元数据与清单不一致。")
        expected_files = {name: grouped[identity][name]}
        for item in manifest["files"]:
            relative = f"collections/{manifest_id}/{item['path']}"
            expected_files[relative] = {"path": relative, "owner_id": identity, "size": item["bytes"], "sha256": item["sha256"]}
        if expected_files != grouped[identity]:
            raise MigrationError("原始集合外部文件登记不闭合。")
    for identity, payload in details.items():
        from .detail_store import DetailReader, DetailError
        try:
            reader = DetailReader(root / "research-details", identity)
            if reader.verify() != payload:
                raise MigrationError("研究明细数据库记录与文件清单不一致。")
        except (DetailError, OSError, ValueError):
            raise MigrationError("研究明细文件无法核验。") from None
        prefix = f"research-details/{reader.manifest_id}/"
        manifest_path = prefix + "manifest.json"
        expected_files = {manifest_path: {"path": manifest_path, "owner_id": identity,
            "size": (reader.directory / "manifest.json").stat().st_size, "sha256": reader.manifest_id}}
        for table in reader.tables.values():
            for item in table["files"]:
                relative = prefix + item["path"]
                expected_files[relative] = {"path": relative, "owner_id": identity,
                    "size": item["bytes"], "sha256": item["sha256"]}
        if expected_files != grouped[identity]:
            raise MigrationError("研究明细外部文件登记不闭合。")
    for identity, payload in evidence_sources.items():
        expected_file = {"path": payload["path"], "owner_id": identity,
                         "size": payload["bytes"], "sha256": payload["sha256"]}
        if grouped[identity] != {payload["path"]: expected_file}:
            raise MigrationError("证据来源外部文件归属不闭合。")
    from .v04_inputs import Dataset
    from .contracts import ResearchBlocked
    for identity, payload in v04_datasets.items():
        name = payload["data_file"]
        if set(grouped[identity]) != {name} | set(v04_portable_files.get(identity, {})) or grouped[identity][name]["sha256"] != payload["file_sha256"]:
            raise MigrationError("v0.4资料原件文件登记不闭合。")
        path = _local_file(root, name)
        if not payload.get("storage_format") and path.stat().st_size > MAX_DATASET_BYTES:
            raise MigrationError("v0.4资料原件超过安全读取上限。")
        try:
            data = _read_v04_dataset(path)
        except (ResearchBlocked, ValueError, TypeError, KeyError):
            raise MigrationError("v0.4资料原件不符合保存时的数据合同。") from None
        expected = {"dataset_sha256": data.identity, "evidence_kind": data.evidence,
                    "security_count": len(data.securities), "row_count": len(data.data["bars"]),
                    "start_date": data.calendar[0], "end_date": data.calendar[-1], "source_manifest": data.data.get("source_manifest", []),
                    "source_family": data.data.get("source_family"), "calendar_coverage": data.data.get("calendar_coverage")}
        if payload.get("storage_format"):
            expected["storage_format"] = data.manifest["format"]
        if any(payload.get(key) != value for key, value in expected.items()):
            raise MigrationError("v0.4资料原件与数据库摘要或证据身份不一致。")
        if payload.get("trading_calendar") is not None and payload["trading_calendar"] != data.calendar:
            raise MigrationError("v0.4轻量交易日历与数据原件不一致。")
        source_evidence = data.data.get("source_evidence_id")
        if "source_evidence_id" in payload and payload["source_evidence_id"] != source_evidence:
            raise MigrationError("v0.4资料原件来源证明与登记摘要不一致。")
        if source_evidence:
            with sqlite3.connect(database) as db:
                source_kind = db.execute("SELECT kind FROM documents WHERE id=?", (source_evidence,)).fetchone()
            if source_kind != ("v04_independent_evidence",):
                raise MigrationError("v0.4资料缺少绑定的原件证明。")
        if data.data.get("full_shsz_membership_evidence"):
            from .v04_scope import bind_archived_membership
            if not bind_archived_membership(data, root, {row["path"]:row for row in files}):
                raise MigrationError("v0.4全市场范围证明未与实际封存的审核、证券集合和官方原件闭合。")
        if payload.get("write_validation_proof"):
            from .v04_partitioned import open_registered_partitioned
            try:
                checked = open_registered_partitioned(path, expected_sha256=payload["file_sha256"],
                    expected_identity=payload["dataset_sha256"], validation_proof=payload["write_validation_proof"])
                checked.close()
            except (ResearchBlocked, ValueError, TypeError, KeyError):
                raise MigrationError("v0.4分区写入核验证明与完整读回后的原件不一致。") from None
        if hasattr(data, "close"):
            data.close()
        del data
    from .v04_ingestion import _validated_rows
    from .v04_objects import resolve_summary
    from .v04_streaming import validate_factor_checkpoint
    from .v04_streaming import validate_layer_checkpoint
    from .v04_postprocess import validate_summary_checkpoint
    with sqlite3.connect(database) as db:
        for (raw,) in db.execute("SELECT payload FROM documents WHERE kind='v04_corporate_preview'"):
            payload = _decode(raw)
            dataset = v04_datasets[payload["dataset_id"]]
            data = _read_v04_dataset(_local_file(root, dataset["data_file"]))
            source = _decode(db.execute("SELECT payload FROM documents WHERE id=?", (payload["source_id"],)).fetchone()[0])
            from .v04_corporate import enrich_action, complete_source_issue
            try:
                if payload.get("source_issue_id"):
                    from .v04_corporate_evidence import issue_identity
                    issue = next((value for value in data.iter_corporate_issues(securities=[payload.get("security_id")])
                        if issue_identity(value) == payload["source_issue_id"]), None)
                    saved_issue = payload["request"].get("source_issue")
                    if issue is None or not isinstance(saved_issue, dict) or issue_identity(saved_issue) != issue_identity(issue):
                        raise MigrationError("公司行为缺项预览未绑定所选资料的原始问题。")
                    reproduced = complete_source_issue(saved_issue, payload.get("terms"), source=source["source"], security_id=payload.get("security_id"))
                else:
                    action = data.find_corporate_action(payload.get("base_event_id"), payload.get("base_revision_id"))
                    reproduced = None if action is None else enrich_action(action, payload.get("amendments", {}), source=source["source"])
            finally:
                if hasattr(data, "close"):
                    data.close()
            if reproduced != payload["request"]["action"]:
                raise MigrationError("公司行为预览无法由指定资料版本、补充条款和上传原件重新得到。")
        for (raw,) in db.execute("SELECT payload FROM documents WHERE kind='v04_factor_step'"):
            payload = _decode(raw)
            dataset = v04_datasets["v04-dataset-" + payload["signature"]["dataset_id"]]
            validate_factor_checkpoint(Path(root), payload, security_count=dataset["security_count"])
        for (raw,) in db.execute("SELECT payload FROM documents WHERE kind='v04_layer_step'"):
            validate_layer_checkpoint(Path(root), _decode(raw))
        for (raw,) in db.execute("SELECT payload FROM documents WHERE kind='v04_backtest_report_step'"):
            payload = _decode(raw)
            validate_summary_checkpoint(Path(root), payload, security_count=v04_datasets["v04-dataset-" + payload["dataset_id"]]["security_count"])
        for identity, kind, raw in db.execute("SELECT id,kind,payload FROM documents WHERE kind IN ('v04_preparation','v04_backtest_step','v04_run')"):
            try:
                payload = load_account(db, kind, raw, identity)
            except AccountStorageError:
                raise MigrationError("账户快照存储正文校验失败。") from None
            def validate_objects(value):
                if isinstance(value, dict):
                    for ref_name, summary_name in (("prepared_ref", "prepared"), ("record_ref", "record")):
                        if ref_name in value or (isinstance(value.get(summary_name), dict) and value[summary_name].get("details_external")):
                            if summary_name in value:
                                actual_summary = value[summary_name]
                            elif ref_name == "record_ref":
                                actual_summary = {k:v for k,v in value.items() if k != "record_ref"}
                            else:
                                raise MigrationError("逐日明细缺少对应摘要。")
                            resolve_summary(Path(root), actual_summary, value.get(ref_name))
                    if value.get("daily_details_external") or "daily" in value:
                        for summary in value.get("daily", []):
                            resolve_summary(Path(root), summary, summary.get("record_ref"),
                                            external=value.get("daily_details_external", False), embedded=True)
                    for key, item in value.items():
                        if key not in {"prepared_ref", "record_ref", "daily"}:
                            validate_objects(item)
                elif isinstance(value, list):
                    for item in value:
                        validate_objects(item)
            validate_objects(payload)
    with sqlite3.connect(database) as db:
        update_rows = {row[0]: (row[1], _decode(row[2])) for row in db.execute("SELECT id,kind,payload FROM documents WHERE kind IN ('v04_update_receipt','v04_update_config','v04_update_run','v04_update_session')")}
    for identity, (kind, payload) in update_rows.items():
        if kind == "v04_update_receipt" and payload.get("raw_path"):
            raw = _local_file(root, payload["raw_path"]).read_bytes()
            try:
                if payload.get("accepted"):
                    _validated_rows(raw, {"accepted": True, "rows": payload["rows"], "response_sha256": payload["raw_sha256"], "at_limit": False}, payload["request"])
                if payload.get("shared_provider_receipt") is not None:
                    from .v04_ingestion import validate_shared_receipt
                    with sqlite3.connect(database) as db:
                        attempt = _decode(db.execute("SELECT payload FROM documents WHERE id=?", (payload["attempt_id"],)).fetchone()[0])
                    session = update_rows[attempt["session_id"]][1]
                    config = update_rows[session["config_id"]][1]["definition"]
                    validate_shared_receipt(payload, attempt, raw=raw, expected_day=session["date"],
                                            expected_refresh_time=config["refresh_time"])
            except (ValueError, TypeError, KeyError):
                raise MigrationError("更新响应原件不能复算为已登记观察。") from None
        elif kind == "v04_update_config":
            config = payload["definition"]
            seed = _read_v04_dataset(_local_file(root, v04_datasets[config["seed_dataset_id"]]["data_file"]))
            for sid, code in config["security_map"].items():
                item = seed.securities.get(sid)
                if not item or item["market"] != ("SSE" if code.endswith(".SH") else "SZSE") or any(item.get(key) is not None and item[key] != code for key in ("code", "ts_code", "provider_code")):
                    raise MigrationError("更新配置的证券代码与种子资料身份不一致。")
            del seed
        elif kind == "v04_update_run" and payload.get("dataset_id"):
            dataset = _read_v04_dataset(_local_file(root, v04_datasets[payload["dataset_id"]]["data_file"]))
            if dataset.data.get("update_session_id") != payload["session_id"]:
                raise MigrationError("更新结果与生成资料的逻辑作业身份不一致。")
            for source in dataset.data.get("source_manifest", []):
                receipt = update_rows.get(source.get("receipt_id"))
                if not receipt or receipt[0] != "v04_update_receipt" or receipt[1]["session_id"] != payload["session_id"] or not receipt[1]["accepted"] or source.get("id") != receipt[1]["raw_sha256"]:
                    raise MigrationError("更新资料来源没有匹配同作业的有效原件回执。")
            del dataset
    from .daily_research import check_bundle, compile_inputs
    for identity, payload in daily_inputs.items():
        prefix = "daily-inputs/" + payload["manifest_id"] + "/"
        directory = Path(root) / prefix
        if payload.get("schema_version") == "lqw-multiyear-inputs-v1":
            from .multiyear_inputs import check_bundle as check_multiyear_bundle
            manifest = check_multiyear_bundle(directory)[0]
        else:
            manifest, _, _ = check_bundle(directory)
        expected = {prefix + f["path"] for f in manifest["files"]} | {prefix + "manifest.json"}
        if set(grouped[identity]) != expected or manifest["id"] != payload["manifest_id"]:
            raise MigrationError("日频研究原件文件登记不闭合。")
    for identity, payload in snapshots.items():
        if payload.get("evidence") == "research_model":
            source = payload["source"]
            input_id = daily_inputs[source["daily_input_id"]]["manifest_id"]
            if source.get("input_kind") == "lqw-multiyear-inputs-v1":
                from .multiyear_inputs import compile_inputs as compile_multiyear_inputs
                expected, _ = compile_multiyear_inputs(Path(root) / "daily-inputs" / input_id)
            else:
                expected, _ = compile_inputs(root, source["collection_id"], Path(root) / "daily-inputs" / input_id)
            if hashlib.sha256(canonical(expected).encode()).hexdigest() != identity:
                raise MigrationError("日频快照无法从原始资料复算；迁移没有保留数据合同。")
    return [{key: item[key] for key in ("path", "size", "sha256")} for item in files]


def _sanitize(database, *, imported=False, origin=None):
    with closing(sqlite3.connect(database)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("DELETE FROM meta WHERE key NOT IN (" + ",".join("?" for _ in SAFE_META) + ")", SAFE_META)
        settings_row = db.execute("SELECT value FROM meta WHERE key='settings'").fetchone()
        if not settings_row:
            raise MigrationError("工作区缺少设置。")
        settings = _decode(settings_row[0])
        if not isinstance(settings, dict):
            raise MigrationError("工作区设置格式无效。")
        settings["schedule_enabled"], settings["ai_enabled"] = False, False
        db.execute("UPDATE meta SET value=? WHERE key='settings'", (canonical(settings),))
        db.execute("UPDATE tasks SET status='interrupted',worker_id=NULL,heartbeat=NULL,message=? WHERE status IN ('running','queued')", ("迁移后不自动执行历史未完成任务",))
        # Keychain references, like secrets, do not travel to another machine.
        for identity, raw in db.execute("SELECT id,payload FROM tasks WHERE kind='ai_credential'").fetchall():
            value = _decode(raw)
            value.pop("candidate_account", None)
            value["requires_reconfiguration"] = True
            db.execute("UPDATE tasks SET payload=? WHERE id=?", (canonical(value), identity))
        if imported:
            db.execute("INSERT INTO meta VALUES('instance_id',?)", (canonical(str(uuid.uuid4())),))
            db.execute("INSERT INTO meta VALUES('credentials_require_setup','true')")
            db.execute("INSERT INTO meta VALUES('migration_origin',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (canonical(origin),))
        db.commit()
        db.execute("PRAGMA journal_mode=DELETE")
        # Credential references must not survive in free database pages either.
        db.execute("VACUUM")


def _historical_replay(database, current):
    results = []
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        for identity, raw in db.execute("SELECT id,payload FROM documents WHERE kind IN ('run','v04_run') ORDER BY id"):
            provenance = _decode(raw).get("provenance")
            verified = isinstance(provenance, dict)
            if verified:
                try:
                    _build_manifest(provenance)
                except MigrationError:
                    verified = False
            code_matches = verified and provenance["source_sha256"] == current["source_sha256"]
            runtime_matches = verified and all(provenance.get(key) == current.get(key) for key in ("python", "sqlite", "architecture"))
            results.append({"run_id": identity, "provenance_verified": verified, "source_code_matches": code_matches,
                            "runtime_matches": runtime_matches, "exact_replay_available": code_matches and runtime_matches})
    return results


@contextmanager
def _frozen_collection_export_guard(store):
    """Never export a stale budget while an unpublished attempt exists.

    Scoped imports are also read-only for collection. This comparison preserves
    the full latest resource history for inspection, without portable secrets.
    """
    staging = store.root / ".ingestion-staging"
    descriptors = []
    try:
        if staging.is_symlink():
            raise MigrationError("采集暂存目录不安全，不能导出。")
        for directory in sorted(staging.glob("collect-*")) if staging.exists() else []:
            path = directory / "checkpoint.sqlite3"
            if directory.is_symlink() or path.is_symlink():
                raise MigrationError("采集检查点不安全，不能导出。")
            if not path.is_file():
                continue
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                row = db.execute("SELECT value FROM meta WHERE key='config'").fetchone()
                config = _decode(row[0]) if row else {}
                if not config.get("research_scope"):
                    continue
            descriptor = os.open(directory / ".lock", os.O_RDONLY | os.O_NOFOLLOW)
            descriptors.append(descriptor)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise MigrationError("冻结个案仍在采集，请等待结束或取消后再导出。") from None
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                actual = sorted(db.execute("SELECT id,attempts,status,error FROM requests").fetchall())
                meta = {key: _decode(value) for key, value in db.execute("SELECT key,value FROM meta")}
            published = [doc for doc in store.iter_documents("data_collection") if doc.get("job_id") == directory.name]
            if not any(sorted((row["id"], row["attempts"], row["status"], row["error"]) for row in doc["requests"]) == actual
                       and doc.get("journal_state") == {"stage": meta.get("stage"), "block_reason": meta.get("block_reason")}
                       and doc.get("config") == meta.get("config") for doc in published):
                raise MigrationError("冻结个案存在尚未归档的请求或中断预占；请先离线封存采集检查点，再导出，不能从旧备份恢复请求额度。")
        yield
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def export_workspace(store: Store, *, fail_after_files=None) -> dict:
    export_dir = store.root / "exports"
    if export_dir.is_symlink() or not export_dir.is_dir():
        raise MigrationError("导出目录无效或为符号链接。")
    destination = export_dir / f"workspace-{uuid.uuid4().hex}.lqw.zip"
    temporary = destination.with_suffix(".partial")
    scratch = Path(tempfile.mkdtemp(prefix=".export-", dir=store.root))
    try:
        # Database backup and all external-file reads share the publisher lock.
        with store.freeze(), _frozen_collection_export_guard(store):
            database = scratch / "workspace.sqlite3"
            store.backup(database)
            _sanitize(database)
            referenced = _validate_workspace(store.root, database)
            files = [{"path": "workspace.sqlite3", "size": database.stat().st_size, "sha256": _hash(database)}, *referenced]
            required = sum(x["size"] for x in files)
            if required > MAX_EXPANDED or shutil.disk_usage(store.root).free < required + 16 * 1024**2:
                raise MigrationError("空间不足或数据包超过已冻结的体积上限。")
            build = _build_manifest(build_identity())
            manifest = {"format": FORMAT, "schema_version": SCHEMA_VERSION, "app_version": __version__, "created_at": utcnow(), "files": files,
                        "source_build_manifest": build, "credentials_included": False, "schedule_enabled": False}
            manifest, sections = _transport_manifest(manifest)
            manifest_raw = canonical(manifest).encode()
            transport_bytes = len(manifest_raw) + sum(section["size"] for section in sections)
            if required + transport_bytes > MAX_EXPANDED or shutil.disk_usage(store.root).free < required + transport_bytes + 16 * 1024**2:
                raise MigrationError("空间不足或含完整清单的数据包超过解压体积上限。")
            with zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
                for index, item in enumerate(files):
                    if fail_after_files is not None and index >= fail_after_files:
                        raise MigrationError("导出故障注入；原工作区保持原状。")
                    archive.write(database if item["path"] == "workspace.sqlite3" else store.root / item["path"], item["path"])
                if sections:
                    for expected, (name, raw, count) in zip(sections, _manifest_sections(files), strict=True):
                        if expected != {"path": name, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "entries": count}:
                            raise MigrationError("生成过程中清单分片发生改变。")
                        archive.writestr(name, raw)
                archive.writestr("manifest.json", manifest_raw)
            with zipfile.ZipFile(temporary) as archive:
                # The publication lock covers cooperating writers. It cannot
                # stop an external editor touching files between hash and copy.
                # Verify the actual ZIP bytes against the frozen manifest.
                for item in files:
                    member = archive.getinfo(item["path"])
                    sha = hashlib.sha256()
                    with archive.open(member) as stream:
                        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                            sha.update(chunk)
                    if member.file_size != item["size"] or sha.hexdigest() != item["sha256"]:
                        raise MigrationError("复制期间文件发生改变，生成的数据包未发布。")
                checked, checked_sections = _read_transport_files(archive, _decode(archive.read("manifest.json")))
                if checked != files or checked_sections != {section["path"] for section in sections}:
                    raise MigrationError("生成的数据包清单无法完整读回。")
            os.replace(temporary, destination)
        return {"path": str(destination), "sha256": _hash(destination), "bytes": destination.stat().st_size, "file_count": len(files), "source_build_manifest": build, "status": "completed"}
    except Exception as exc:
        if isinstance(exc, MigrationError):
            raise
        raise MigrationError("工作区校验失败；原工作区未改变。") from None
    finally:
        temporary.unlink(missing_ok=True)
        shutil.rmtree(scratch)


def import_workspace(archive_path: Path | str, parent: Path | str, *, fail_before_publish=False) -> dict:
    archive_path = Path(archive_path).expanduser().resolve()
    parent = Path(parent).expanduser().resolve()
    if not archive_path.is_file():
        raise MigrationError("没有找到所选数据包。")
    parent.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix=".import-", dir=parent))
    target = parent / f"imported-{uuid.uuid4().hex}"
    try:
        with zipfile.ZipFile(archive_path) as archive:
            members = archive.infolist()
            if len(members) > MAX_FILES or not members:
                raise MigrationError("数据包文件数量超出限制。")
            seen, expanded = set(), 0
            for member in members:
                name = _safe_name(member.filename)
                normalized = unicodedata.normalize("NFC", name).casefold()
                if normalized in seen or member.is_dir() or member.flag_bits & 1:
                    raise MigrationError("数据包包含重复路径、目录项或加密成员。")
                seen.add(normalized)
                if stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG):
                    raise MigrationError("数据包不允许符号链接或特殊文件。")
                expanded += member.file_size
                if expanded > MAX_EXPANDED or member.file_size > MAX_EXPANDED:
                    raise MigrationError("解压体积超出限制。")
            if shutil.disk_usage(parent).free < expanded + 16 * 1024**2:
                raise MigrationError("磁盘空间不足，原工作区未改变。")
            info = archive.getinfo("manifest.json")
            if info.file_size > MAX_MANIFEST:
                raise MigrationError("清单体积异常。")
            manifest = _decode(archive.read(info))
            if not isinstance(manifest, dict) or manifest.get("format") not in {FORMAT, SECTIONED_FORMAT} or manifest.get("schema_version") != SCHEMA_VERSION or manifest.get("app_version") not in READABLE_APP_VERSIONS:
                raise MigrationError("数据包或应用版本不兼容；尚无已登记的升级路径。")
            _no_credentials(manifest)
            if manifest.get("credentials_included") is not False or manifest.get("schedule_enabled") is not False:
                raise MigrationError("数据包不符合凭据和调度隔离合同。")
            source_build = _build_manifest(manifest.get("source_build_manifest"))
            current_build = _build_manifest(build_identity())
            files, section_names = _read_transport_files(archive, manifest)
            if not isinstance(files, list) or not files or any(not isinstance(x, dict) or set(x) != {"path", "size", "sha256"} for x in files):
                raise MigrationError("文件清单无效。")
            names = [_safe_name(x.get("path")) for x in files]
            if len(set(names)) != len(names) or "manifest.json" in names or set(names) & section_names or "workspace.sqlite3" not in names or set(names) | {"manifest.json"} | section_names != {m.filename for m in members}:
                raise MigrationError("数据包内容与清单不一致。")
            for item in files:
                name = item["path"]
                if name != "workspace.sqlite3" and not name.startswith(("snapshots/", "collections/", "research-details/", "evidence-sources/", "daily-inputs/", "v04-inputs/")):
                    if not name.startswith(V04_FILE_PREFIXES):
                        raise MigrationError("清单包含不允许迁移的文件。")
                member = archive.getinfo(name)
                if type(item.get("size")) is not int or item["size"] != member.file_size or not _sha256(item.get("sha256")):
                    raise MigrationError("文件体积或哈希与清单不一致。")
                output = scratch / name
                output.parent.mkdir(parents=True, exist_ok=True)
                size, sha = 0, hashlib.sha256()
                with archive.open(member) as source, output.open("xb") as destination:
                    while chunk := source.read(1024 * 1024):
                        size += len(chunk)
                        if size > item["size"]:
                            raise MigrationError("实际解压体积超出清单。")
                        destination.write(chunk)
                        sha.update(chunk)
                if size != item["size"] or sha.hexdigest() != item["sha256"]:
                    raise MigrationError("数据包哈希校验失败，原工作区未改变。")
        references = _validate_workspace(scratch, scratch / "workspace.sqlite3")
        expected = {x["path"]: (x["size"], x["sha256"]) for x in files if x["path"] != "workspace.sqlite3"}
        if {x["path"]: (x["size"], x["sha256"]) for x in references} != expected:
            raise MigrationError("数据库与外部文件引用不闭合。")
        matches = source_build["source_sha256"] == current_build["source_sha256"]
        runtime_matches = all(source_build.get(key) == current_build.get(key) for key in ("python", "sqlite", "architecture"))
        historical = _historical_replay(scratch / "workspace.sqlite3", current_build)
        origin = {"source_build_manifest": source_build, "import_build_manifest": current_build, "source_code_matches": matches,
                  "runtime_matches": runtime_matches, "historical_replay_status": historical,
                  "exact_replay_available": matches and runtime_matches and all(run["exact_replay_available"] for run in historical),
                  "imported_at": utcnow(), "archive_sha256": _hash(archive_path)}
        _sanitize(scratch / "workspace.sqlite3", imported=True, origin=origin)
        # Store checks and initialization must succeed before target is visible.
        restored = Store(scratch)
        instance_id = restored.meta("instance_id")
        with restored.connect() as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        if fail_before_publish:
            raise MigrationError("导入故障注入；原工作区未改变。")
        os.replace(scratch, target)
        return {"path": str(target), "instance_id": instance_id, "status": "completed", "activated": False, "schedule_enabled": False, **origin,
                "message": "已验证并导入新工作区。凭据需重新配置；当前工作区未切换。" if matches else "已导入供查看；源码身份不同，不能声称同版本精确复算。"}
    except Exception as exc:
        if isinstance(exc, MigrationError):
            raise
        raise MigrationError("数据包损坏或格式不符；原工作区未改变。") from None
    finally:
        if scratch.exists():
            shutil.rmtree(scratch)
