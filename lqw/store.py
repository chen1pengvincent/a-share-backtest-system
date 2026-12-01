"""Versioned local records and a durable single-worker queue.

All publishers and migration hold the same workspace lock. SQLite alone does
not make external snapshot files transactional.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import uuid

from . import _filelock as fcntl
from .v04_plan_storage import encode_plan, load_plan, reject_misplaced_envelope, PlanStorageError
from .v04_account_storage import encode_account, load_account, PATHS as ACCOUNT_PATHS, AccountStorageError


SCHEMA_VERSION = 1
MIN_SQLITE = (3, 51, 3)
MIN_STANDARD_SQLITE = (3, 35, 0)


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class StoreError(ValueError):
    pass


class Store:
    def __init__(self, root: Path | str, *, allow_standard_sqlite: bool | None = None):
        if allow_standard_sqlite is None:
            allow_standard_sqlite = os.environ.get("LQW_ALLOW_STANDARD_SQLITE", "").strip().lower() in {"1", "true", "yes"}
        if sqlite3.sqlite_version_info >= MIN_SQLITE:
            self._journal_mode = "WAL"
        elif allow_standard_sqlite and sqlite3.sqlite_version_info >= MIN_STANDARD_SQLITE:
            # Older SQLite builds (<3.51.3) fall back to DELETE journal mode instead of WAL
            # so standard Python 3.11-3.13 runtimes on Windows/Linux/macOS remain safe.
            self._journal_mode = "DELETE"
        else:
            raise StoreError("SQLite 运行库低于 3.51.3，禁止写入；请使用应用自带运行时或通过 `ashare` 入口运行。")
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not self.root.is_dir():
            raise StoreError("工作区不是目录。")
        self.path = self.root / "workspace.sqlite3"
        self._lock = threading.RLock()
        self._local = threading.local()
        # Ephemeral clock values apply only to the currently executing process.
        # They are neither user settings nor portable database state.
        self._execution_deadlines = {}
        with self.freeze():
            if self.path.exists():
                check = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
                try:
                    check.execute("PRAGMA trusted_schema=OFF")
                    row = check.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                    if not row or json.loads(row[0]) != SCHEMA_VERSION:
                        raise StoreError("工作区格式不兼容；保留原库，未执行未知升级。")
                except sqlite3.DatabaseError:
                    raise StoreError("已有数据库格式无法识别，原库未修改。") from None
                finally:
                    check.close()
            with self.connect() as db:
                db.executescript("""
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS documents (
                  id TEXT PRIMARY KEY, kind TEXT NOT NULL, created_at TEXT NOT NULL,
                  payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS documents_kind ON documents(kind, created_at);
                CREATE TABLE IF NOT EXISTS files (
                  path TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES documents(id),
                  size INTEGER NOT NULL CHECK(size >= 0), sha256 TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tasks (
                  id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
                  idempotency_key TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
                  progress REAL NOT NULL DEFAULT 0, message TEXT NOT NULL DEFAULT '',
                  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                  started_at TEXT, heartbeat TEXT, worker_id TEXT,
                  cancel_requested INTEGER NOT NULL DEFAULT 0,
                  result TEXT, error TEXT);
                """)
                version = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                if version and json.loads(version[0]) != SCHEMA_VERSION:
                    raise StoreError("工作区格式不兼容；保留原库，未执行未知升级。")
                db.execute("INSERT OR IGNORE INTO meta VALUES('schema_version',?)", (canonical(SCHEMA_VERSION),))
                db.execute("INSERT OR IGNORE INTO meta VALUES('instance_id',?)", (canonical(str(uuid.uuid4())),))
                db.execute("INSERT OR IGNORE INTO meta VALUES('settings',?)", (canonical({"schedule_enabled": False, "ai_enabled": False, "timezone": "Asia/Shanghai", "daily_time": "21:30", "max_candidates": 10, "max_depth": 2, "timeout_seconds": 3600}),))
        for name in ("snapshots", "exports", "diagnostics"):
            (self.root / name).mkdir(exist_ok=True, mode=0o700)

    @contextmanager
    def connect(self):
        shared = getattr(self._local, "document_transaction", None)
        if shared is not None:
            yield shared
            return
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA busy_timeout=30000")
            db.execute(f"PRAGMA journal_mode={self._journal_mode}")
            db.execute("PRAGMA synchronous=FULL")
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def document_transaction(self):
        """Publish interdependent document identities together, including existing Store callers."""
        with self.freeze(), self.connect() as db:
            previous = getattr(self._local, "document_transaction", None)
            self._local.document_transaction = db
            try:
                yield
            finally:
                self._local.document_transaction = previous

    @contextmanager
    def freeze(self):
        """Reentrant for one Store, exclusive across workers/processes."""
        with self._lock:
            depth = getattr(self._local, "depth", 0)
            self._local.depth = depth + 1
            if depth:
                try:
                    yield
                finally:
                    self._local.depth -= 1
                return
            fd = os.open(self.root / ".publish.lock", os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
                self._local.depth = 0

    def meta(self, key, default=None):
        with self.connect() as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self, key, value):
        with self.freeze(), self.connect() as db:
            db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, canonical(value)))

    def add_document(self, kind: str, payload: dict, document_id: str | None = None):
        if not isinstance(payload, dict):
            raise StoreError("版本内容必须是对象。")
        semantic_raw = canonical(payload)
        semantic_sha = hashlib.sha256(semantic_raw.encode()).hexdigest()
        identity = document_id or f"{kind}-{semantic_sha[:24]}"
        created = utcnow()
        try:
            reject_misplaced_envelope(kind, payload)
            with self.freeze(), self.connect() as db:
                old = db.execute("SELECT kind,payload_sha256,payload FROM documents WHERE id=?", (identity,)).fetchone()
                if old:
                    same = old["kind"] == kind and old["payload_sha256"] == semantic_sha
                    if old["kind"] == kind and (kind == "v04_plan" or kind in ACCOUNT_PATHS):
                        same = (hashlib.sha256(old["payload"].encode()).hexdigest() == old["payload_sha256"]
                                and canonical(load_plan(old["payload"]) if kind == "v04_plan" else
                                              load_account(db, kind, old["payload"], identity)) == semantic_raw)
                    if not same:
                        raise StoreError("相同版本标识出现不同内容；旧版本未覆盖。")
                else:
                    stored = encode_plan(payload) if kind == "v04_plan" else encode_account(db, kind, payload, created)
                    raw = canonical(stored)
                    db.execute("INSERT INTO documents VALUES(?,?,?,?,?)", (identity, kind, created, raw, hashlib.sha256(raw.encode()).hexdigest()))
        except (PlanStorageError, AccountStorageError) as error:
            raise StoreError(str(error)) from None
        return self.get_document(identity)

    def get_document(self, identity):
        with self.connect() as db:
            row = db.execute("SELECT * FROM documents WHERE id=?", (identity,)).fetchone()
            if not row:
                raise KeyError(identity)
            raw = row["payload"]
            if hashlib.sha256(raw.encode()).hexdigest() != row["payload_sha256"]:
                raise StoreError("版本内容哈希不一致。")
            try:
                value = load_plan(raw) if row["kind"] == "v04_plan" else load_account(db, row["kind"], raw, identity)
                reject_misplaced_envelope(row["kind"], value)
            except (PlanStorageError, AccountStorageError) as error:
                raise StoreError(str(error)) from None
            return {**value, "id": row["id"], "kind": row["kind"], "created_at": row["created_at"]}

    def documents(self, kind):
        return list(self.iter_documents(kind))

    def iter_documents(self, kind):
        """Verify one immutable payload at a time instead of retaining all results."""
        with self.connect() as db:
            rows = db.execute("SELECT id FROM documents WHERE kind=? ORDER BY created_at DESC,id", (kind,)).fetchall()
        for row in rows:
            yield self.get_document(row[0])

    def register_files(self, owner_id, directory: Path):
        directory = Path(directory).resolve()
        if not directory.is_relative_to(self.root):
            raise StoreError("外部文件目录越出工作区。")
        files = []
        for path in sorted(directory.rglob("*")):
            if path.is_symlink():
                raise StoreError("数据快照不允许符号链接。")
            if not path.is_file():
                continue
            hasher = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(chunk)
            files.append((path.relative_to(self.root).as_posix(), owner_id, path.stat().st_size, hasher.hexdigest()))
        with self.freeze(), self.connect() as db:
            for record in files:
                old = db.execute("SELECT owner_id,size,sha256 FROM files WHERE path=?", (record[0],)).fetchone()
                if old and tuple(old) != record[1:]:
                    raise StoreError("不可变文件已变化。")
                db.execute("INSERT OR IGNORE INTO files VALUES(?,?,?,?)", record)

    def enqueue(self, kind, payload, idempotency_key=None):
        identity, now = f"task-{uuid.uuid4().hex}", utcnow()
        key = idempotency_key or identity
        raw = canonical(payload)
        with self.freeze(), self.connect() as db:
            row = db.execute("SELECT id,kind,payload FROM tasks WHERE idempotency_key=?", (key,)).fetchone()
            if row:
                if row["kind"] != kind or row["payload"] != raw:
                    raise StoreError("同一幂等标识不能绑定不同任务。")
                identity = row["id"]
            else:
                db.execute("INSERT INTO tasks(id,kind,payload,idempotency_key,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)", (identity, kind, raw, key, "queued", now, now))
        return self.task(identity)

    def task(self, identity):
        with self.connect() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (identity,)).fetchone()
        if not row:
            raise KeyError(identity)
        item = dict(row)
        for field in ("payload", "result", "error"):
            item[field] = json.loads(item[field]) if item[field] else None
        if item["result"] and isinstance(item["result"], dict):
            item["result_id"] = item["result"].get("id")
        return item

    def tasks(self):
        with self.connect() as db:
            ids = db.execute("SELECT id FROM tasks ORDER BY created_at DESC,id LIMIT 500").fetchall()
        return [self.task(row[0]) for row in ids]

    def claim(self, worker_id):
        now = utcnow()
        with self.freeze(), self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT id FROM tasks WHERE status='queued' AND cancel_requested=0
                AND id NOT IN (SELECT value FROM json_each((SELECT value FROM meta WHERE key='web_held_tasks')))
                ORDER BY CASE WHEN kind IN ('v04_daily','v04_execute') THEN 0 WHEN kind='v04_update' THEN 1 ELSE 2 END,created_at,id LIMIT 1""").fetchone()
            if not row:
                return None
            identity = row[0]
            db.execute("UPDATE tasks SET status='running',started_at=?,updated_at=?,heartbeat=?,worker_id=?,message=? WHERE id=? AND status='queued'", (now, now, now, worker_id, "正在执行", identity))
        return self.task(identity)

    def hold_previous_web_queue(self):
        """The web-only entry formerly left queued work unprocessed until explicitly started."""
        with self.freeze(), self.connect() as db:
            if not db.execute("SELECT 1 FROM meta WHERE key='web_held_tasks'").fetchone():
                rows = db.execute("SELECT id FROM tasks WHERE status='queued' AND cancel_requested=0")
                db.execute("INSERT INTO meta VALUES('web_held_tasks',?)", (canonical([r[0] for r in rows]),))

    def release_web_task(self, identity):
        with self.freeze(), self.connect() as db:
            record = db.execute("SELECT value FROM meta WHERE key='web_held_tasks'").fetchone()
            held = json.loads(record[0]) if record else []
            if identity not in held:
                raise StoreError("这项任务不在等待确认的旧队列中。")
            held.remove(identity)
            db.execute("UPDATE meta SET value=? WHERE key='web_held_tasks'", (canonical(held),))
        return self.task(identity)

    def update_task(self, identity, *, status=None, progress=None, message=None, result=None, error=None):
        allowed = {"queued", "running", "succeeded", "failed", "cancelled", "interrupted", "blocked"}
        if status is not None and status not in allowed:
            raise StoreError("未知任务状态。")
        if progress is not None and not 0 <= progress <= 1:
            raise StoreError("进度超出范围。")
        updates = {"updated_at": utcnow(), "heartbeat": utcnow()}
        for name, value in (("status", status), ("progress", progress), ("message", message)):
            if value is not None:
                updates[name] = value
        if result is not None:
            updates["result"] = canonical(result)
        if error is not None:
            updates["error"] = canonical(error)
        with self.freeze(), self.connect() as db:
            db.execute("UPDATE tasks SET " + ",".join(f"{name}=?" for name in updates) + " WHERE id=?", (*updates.values(), identity))

    def cancel(self, identity):
        with self.freeze(), self.connect() as db:
            row = db.execute("SELECT status FROM tasks WHERE id=?", (identity,)).fetchone()
            if not row:
                raise KeyError(identity)
            if row[0] in ("queued", "running"):
                db.execute("UPDATE tasks SET cancel_requested=1,status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END,updated_at=? WHERE id=?", (utcnow(), identity))
        return self.task(identity)

    def recover(self):
        """Call only after obtaining the exclusive worker OS lock.

        Interrupted work is preserved. A user's explicit retry creates a fresh
        task; there is no blind replay of partial external side effects.
        """
        with self.freeze(), self.connect() as db:
            db.execute("UPDATE tasks SET status='interrupted',message=?,updated_at=? WHERE status='running'", ("上次进程中断；原记录保留，可重新提交。", utcnow()))

    def backup(self, destination: Path):
        target = sqlite3.connect(destination)
        try:
            with self.connect() as source:
                source.backup(target)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise StoreError("数据库备份完整性检查失败。")
        finally:
            target.close()

    def publish_snapshot(self, snapshot):
        """Publish immutable files, metadata and their complete ownership atomically.

        A crash before the SQL commit may leave an unreferenced content-addressed
        directory, but never a snapshot record whose file ownership is partial.
        """
        from .data import write_snapshot
        with self.freeze():
            written = write_snapshot(self.root / "snapshots", snapshot)
            return self.publish_snapshot_files(written["id"])

    def publish_snapshot_files(self, identity, *, related_document=None):
        """Register a complete stream-written snapshot without materializing rows."""
        from .data import open_snapshot
        with self.freeze():
            reader = open_snapshot(self.root / "snapshots", identity)
            reader.verify()
            checked = reader.metadata
            payload = {"snapshot_id": identity, **{key: checked.get(key) for key in (
                "evidence", "coverage", "quality", "warnings", "source", "price_basis", "volume_unit", "benchmark_kind")}}
            if checked.get("research_scope") is not None:
                payload["research_scope"] = checked["research_scope"]
            if checked.get("daily_research") is not None:
                payload["daily_research"] = checked["daily_research"]
            raw = canonical(payload)
            sha = hashlib.sha256(raw.encode()).hexdigest()
            directory = self.root / "snapshots" / identity
            records = []
            for path in sorted(directory.rglob("*")):
                if path.is_symlink():
                    raise StoreError("数据快照不允许符号链接。")
                if path.is_file():
                    hasher = hashlib.sha256()
                    with path.open("rb") as stream:
                        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                            hasher.update(chunk)
                    records.append((path.relative_to(self.root).as_posix(), identity, path.stat().st_size,
                                    hasher.hexdigest()))
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                old = db.execute("SELECT kind,payload_sha256 FROM documents WHERE id=?", (identity,)).fetchone()
                if old and (old["kind"] != "snapshot" or old["payload_sha256"] != sha):
                    raise StoreError("相同快照标识出现不同内容；旧版本未覆盖。")
                db.execute("INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)", (identity, "snapshot", utcnow(), raw, sha))
                if related_document is not None:
                    report_id, report_kind, report_payload = related_document
                    report_raw = canonical(report_payload)
                    report_sha = hashlib.sha256(report_raw.encode()).hexdigest()
                    previous = db.execute("SELECT kind,payload_sha256 FROM documents WHERE id=?", (report_id,)).fetchone()
                    if previous and tuple(previous) != (report_kind, report_sha):
                        raise StoreError("快照关联报告出现版本冲突。")
                    db.execute("INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)", (report_id, report_kind, utcnow(), report_raw, report_sha))
                for record in records:
                    old_file = db.execute("SELECT owner_id,size,sha256 FROM files WHERE path=?", (record[0],)).fetchone()
                    if old_file and tuple(old_file) != record[1:]:
                        raise StoreError("不可变文件已变化。")
                    db.execute("INSERT OR IGNORE INTO files VALUES(?,?,?,?)", record)
                actual = db.execute("SELECT path,owner_id,size,sha256 FROM files WHERE owner_id=? ORDER BY path", (identity,)).fetchall()
                if [tuple(row) for row in actual] != records:
                    raise StoreError("快照文件登记不闭合。")
        return self.get_document(identity)

    def publish_result(self, task_id, result, *, kind=None, payload=None, document_id=None,
                       status="succeeded", message="执行完成", error=None):
        """Commit a result and terminal task state together, respecting cancellation.

        Only a running task can publish. A completed, interrupted or cancelled
        task can never be overwritten by a late child process.
        """
        if status not in {"succeeded", "blocked", "failed", "cancelled", "interrupted"}:
            raise StoreError("结果发布必须是终态。")
        if kind and (not isinstance(payload, dict) or not document_id):
            raise StoreError("结果版本必须有内容和标识。")
        with self.freeze(), self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            task = db.execute("SELECT status,cancel_requested FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                raise KeyError(task_id)
            if task["status"] != "running":
                return False
            if task["cancel_requested"]:
                status, result, error, kind = "cancelled", None, None, None
                message = "任务已取消；不发布未完成结果。"
            elif task_id in self._execution_deadlines:
                from .timing import continuous_seconds
                if continuous_seconds() >= self._execution_deadlines[task_id]:
                    status, result, kind = "interrupted", None, None
                    error = {"code": "TASK_TIMEOUT", "message": "达到任务时限，未缩小样本或冒称成功。"}
                    message = "任务超过时限，未发布成功结果；总经过时间包含系统暂停。"
            # Serialization and SQL writes can themselves cross the deadline.
            # A savepoint lets the final check retract only this publication,
            # never any previously committed historical result.
            db.execute("SAVEPOINT result_publication")
            if kind:
                raw = canonical(payload)
                sha = hashlib.sha256(raw.encode()).hexdigest()
                old = db.execute("SELECT kind,payload_sha256 FROM documents WHERE id=?", (document_id,)).fetchone()
                if old and (old["kind"] != kind or old["payload_sha256"] != sha):
                    raise StoreError("相同结果版本出现不同内容；旧版本未覆盖。")
                db.execute("INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)", (document_id, kind, utcnow(), raw, sha))
            now = utcnow()
            db.execute("UPDATE tasks SET status=?,progress=?,message=?,result=?,error=?,updated_at=?,heartbeat=? WHERE id=?", (
                status, 1 if status == "succeeded" else 0, message,
                canonical(result) if result is not None else None, canonical(error) if error is not None else None,
                now, now, task_id))
            if not task["cancel_requested"] and task_id in self._execution_deadlines:
                from .timing import continuous_seconds
                if continuous_seconds() >= self._execution_deadlines[task_id]:
                    db.execute("ROLLBACK TO result_publication")
                    now = utcnow()
                    db.execute("UPDATE tasks SET status=?,progress=?,message=?,result=?,error=?,updated_at=?,heartbeat=? WHERE id=?", (
                        "interrupted", 0, "任务超过时限，未发布成功结果；总经过时间包含系统暂停。", None,
                        canonical({"code": "TASK_TIMEOUT", "message": "达到任务时限，未缩小样本或冒称成功。"}), now, now, task_id))
            db.execute("RELEASE result_publication")
        return True

    def publish_detail_files(self, detail_id):
        """Own the entire checked detail artifact in one durable SQL commit."""
        from .detail_store import DetailReader
        with self.freeze():
            reader = DetailReader(self.root / "research-details", detail_id)
            payload = reader.verify()
            records = []
            for path in sorted(reader.directory.iterdir()):
                hasher = hashlib.sha256()
                with path.open("rb") as source:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        hasher.update(chunk)
                records.append((path.relative_to(self.root).as_posix(), detail_id,
                                path.stat().st_size, hasher.hexdigest()))
            raw = canonical(payload)
            sha = hashlib.sha256(raw.encode()).hexdigest()
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                old = db.execute("SELECT kind,payload_sha256 FROM documents WHERE id=?", (detail_id,)).fetchone()
                if old and tuple(old) != ("research_detail", sha):
                    raise StoreError("相同研究明细身份出现不同内容。")
                db.execute("INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)", (detail_id, "research_detail", utcnow(), raw, sha))
                for record in records:
                    old = db.execute("SELECT owner_id,size,sha256 FROM files WHERE path=?", (record[0],)).fetchone()
                    if old and tuple(old) != record[1:]:
                        raise StoreError("已登记的研究明细发生变化。")
                    db.execute("INSERT OR IGNORE INTO files VALUES(?,?,?,?)", record)
                actual = db.execute("SELECT path,owner_id,size,sha256 FROM files WHERE owner_id=? ORDER BY path", (detail_id,)).fetchall()
                if [tuple(row) for row in actual] != records:
                    raise StoreError("研究明细文件登记不闭合。")
        return self.get_document(detail_id)

    def publish_collection(self, manifest_id):
        """Publish a checked raw collection and all files in one transaction."""
        from .ingestion import validate_collection
        with self.freeze():
            manifest = validate_collection(self.root, manifest_id)
            identity = "collection-" + manifest_id
            payload = {"manifest_id": manifest_id, **manifest["metadata"],
                       "files": manifest["files"], "format": manifest["format"]}
            raw, records = canonical(payload), []
            directory = self.root / "collections" / manifest_id
            for path in sorted(directory.rglob("*")):
                if path.is_symlink():
                    raise StoreError("原始集合不允许符号链接。")
                if path.is_file():
                    hasher = hashlib.sha256()
                    with path.open("rb") as stream:
                        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                            hasher.update(chunk)
                    records.append((path.relative_to(self.root).as_posix(), identity, path.stat().st_size, hasher.hexdigest()))
            sha = hashlib.sha256(raw.encode()).hexdigest()
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                old = db.execute("SELECT kind,payload_sha256 FROM documents WHERE id=?", (identity,)).fetchone()
                if old and tuple(old) != ("data_collection", sha):
                    raise StoreError("相同原始集合身份出现不同内容。")
                db.execute("INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)", (identity, "data_collection", utcnow(), raw, sha))
                for record in records:
                    existing = db.execute("SELECT owner_id,size,sha256 FROM files WHERE path=?", (record[0],)).fetchone()
                    if existing and tuple(existing) != record[1:]:
                        raise StoreError("已发布原始数据文件变化。")
                    db.execute("INSERT OR IGNORE INTO files VALUES(?,?,?,?)", record)
                registered = db.execute("SELECT path,owner_id,size,sha256 FROM files WHERE owner_id=? ORDER BY path", (identity,)).fetchall()
                if [tuple(row) for row in registered] != records:
                    raise StoreError("原始集合文件登记不闭合。")
        return self.get_document(identity)
