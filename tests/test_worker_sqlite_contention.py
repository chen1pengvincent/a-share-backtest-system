import json
import sqlite3
import sys
import time

import pytest

from lqw import launcher, worker
from lqw.store import Store


def running_task(tmp_path):
    store = Store(tmp_path)
    store.enqueue("v04_research", {"type": "backtest"}, "heartbeat-contention")
    return store, store.claim("test-supervisor")


def hold_writer(store):
    db = sqlite3.connect(store.path)
    db.execute("BEGIN IMMEDIATE")
    db.execute("UPDATE meta SET value=value WHERE key='settings'")
    return db


def test_busy_heartbeat_does_not_wait_for_business_writer(tmp_path):
    store, task = running_task(tmp_path)
    writer = hold_writer(store)
    try:
        began = time.monotonic()
        assert worker._try_heartbeat(store, task["id"]) is False
        assert time.monotonic() - began < 1
    finally:
        writer.rollback()
        writer.close()
    assert worker._try_heartbeat(store, task["id"]) is True
    assert store.task(task["id"])["status"] == "running"


def test_busy_heartbeat_preserves_deadline_and_no_progress_rule(tmp_path, monkeypatch):
    store, task = running_task(tmp_path)
    writer = hold_writer(store)
    clock, stopped = [0.0], []
    class Child:
        returncode = None
        def poll(self):
            return self.returncode
    child = Child()
    def stop(owned):
        assert owned is child
        stopped.append(clock[0])
        child.returncode = 130
        writer.rollback()
    monkeypatch.setattr(worker, "continuous_seconds", lambda: clock[0])
    monkeypatch.setattr(worker, "_stop_child", stop)
    monkeypatch.setattr(worker.time, "sleep", lambda _: clock.__setitem__(0, clock[0] + 1))
    try:
        worker._monitor(store, task, child, timeout=1)
    finally:
        writer.rollback()
        writer.close()
    assert stopped == [1.0]
    final = store.task(task["id"])
    assert final["status"] == "interrupted"
    assert final["error"]["code"] == "TASK_TIMEOUT"
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM documents").fetchone()[0] == 0


@pytest.mark.parametrize("code", [sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_CANTOPEN, None])
def test_heartbeat_does_not_hide_other_sqlite_failures(tmp_path, monkeypatch, code):
    store, task = running_task(tmp_path)
    failure = sqlite3.OperationalError("fixture")
    if code is not None:
        failure.sqlite_errorcode = code
    def fail(*args, **kwargs):
        raise failure
    monkeypatch.setattr(worker.sqlite3, "connect", fail)
    with pytest.raises(sqlite3.OperationalError) as caught:
        worker._try_heartbeat(store, task["id"])
    assert caught.value is failure


def test_sqlite_cli_diagnostic_keeps_code_without_arbitrary_text(tmp_path, monkeypatch, capsys):
    failure = sqlite3.OperationalError("PRIVATE_SQL_OR_CREDENTIAL_SENTINEL")
    failure.sqlite_errorcode = sqlite3.SQLITE_BUSY
    failure.sqlite_errorname = "SQLITE_BUSY"
    def fail(_):
        raise failure
    monkeypatch.setattr(launcher, "Store", fail)
    monkeypatch.setattr(sys, "argv", ["lqw", "--workspace", str(tmp_path), "--worker"])
    with pytest.raises(SystemExit) as exit:
        launcher.main()
    assert exit.value.code == 1
    diagnostic = json.loads((tmp_path / "diagnostics/sqlite-error.json").read_text())
    stderr = capsys.readouterr().err
    assert diagnostic["sqlite_errorcode"] == sqlite3.SQLITE_BUSY
    assert diagnostic["sqlite_errorname"] == "SQLITE_BUSY"
    assert "SQLITE_BUSY" in stderr
    assert "PRIVATE_SQL_OR_CREDENTIAL_SENTINEL" not in stderr + json.dumps(diagnostic)
