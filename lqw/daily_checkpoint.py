"""One durable end-of-day boundary for the account and its output streams."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import uuid

from .store import digest


ENGINE_STATE = ("_last_close", "_last_close_dates", "_corporate_reconciled", "log",
                "exit_reasons", "exit_unknown", "_rule_log", "exit_deferred_resume",
                "cap_log", "_cap_templates", "_corporate_start", "_opening_intent")


def file_digest(path, size=None):
    path = Path(path)
    result = hashlib.sha256()
    with path.open("rb") as stream:
        remaining = path.stat().st_size if size is None else size
        while remaining:
            block = stream.read(min(1024 * 1024, remaining))
            if not block:
                raise ValueError("保存点对应的结果文件不完整。")
            result.update(block)
            remaining -= len(block)
    return result.hexdigest()


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class DailyCheckpoint:
    def __init__(self, out, binding):
        self.out = Path(out)
        self.binding = binding
        self.pointer = self.out / "checkpoint.json"

    def save(self, engine, streams, state):
        previous = json.loads(self.pointer.read_text()) if self.pointer.exists() else None
        generation = uuid.uuid4().hex
        directory = self.out / "checkpoints" / generation
        directory.mkdir(parents=True)
        files = {}
        for stream in streams:
            stream.flush()
            os.fsync(stream.fileno())
            path = Path(stream.name)
            size = path.stat().st_size
            files[path.name] = {"bytes": size, "sha256": file_digest(path, size)}
        database = directory / "workspace.sqlite3"
        with engine.store.freeze():
            engine.store.backup(database)
        with database.open("rb") as stream:
            os.fsync(stream.fileno())
        payload = {"format": "daily-checkpoint-v1", "binding": self.binding,
                   "account_id": engine.account_id, "state": state, "files": files,
                   "engine": {key: getattr(engine, key) for key in ENGINE_STATE if hasattr(engine, key)},
                   "strategy_state": engine.strategy_adapter.state if engine.strategy_adapter else None,
                   "database_sha256": file_digest(database)}
        atomic_json(directory / "state.json", payload)
        atomic_json(self.pointer, {"generation": generation, "state_sha256": digest(payload),
                                  "date": state.get("date"), "sessions": state["completed_sessions"]})
        if previous:
            old = previous.get("generation", "")
            if len(old) == 32 and all(c in "0123456789abcdef" for c in old):
                shutil.rmtree(self.out / "checkpoints" / old, ignore_errors=True)

    def restore(self, engine, paths):
        pointer = json.loads(self.pointer.read_text())
        generation = pointer["generation"]
        if len(generation) != 32 or any(c not in "0123456789abcdef" for c in generation):
            raise ValueError("保存点目录无效。")
        directory = self.out / "checkpoints" / generation
        payload = json.loads((directory / "state.json").read_text())
        if (digest(payload) != pointer["state_sha256"] or payload["binding"] != self.binding
                or payload["format"] != "daily-checkpoint-v1" or payload["account_id"] != engine.account_id):
            raise ValueError("保存点与本次数据、源码、策略或执行设置不一致，请创建新的运行。")
        expected = {Path(path).name for path in paths}
        if set(payload["files"]) != expected:
            raise ValueError("保存点的结果文件不一致。")
        database = directory / "workspace.sqlite3"
        if file_digest(database) != payload["database_sha256"]:
            raise ValueError("保存点数据库校验失败。")
        # Validate every committed prefix before rolling anything back. Bytes
        # appended after the saved day belong to the interrupted attempt.
        for name, record in payload["files"].items():
            if file_digest(self.out / name, record["bytes"]) != record["sha256"]:
                raise ValueError("保存点之前的结果已改变，不能继续运行。")
        with engine.store.freeze(), sqlite3.connect(database) as source, engine.store.connect() as target:
            source.backup(target)
        for name, record in payload["files"].items():
            with (self.out / name).open("r+b") as stream:
                stream.truncate(record["bytes"])
        for key in ENGINE_STATE:
            if key in payload["engine"]:
                setattr(engine, key, payload["engine"][key])
            elif hasattr(engine, key):
                delattr(engine, key)
        if engine.strategy_adapter:
            engine.strategy_adapter.state = payload["strategy_state"]
        return payload["state"]
