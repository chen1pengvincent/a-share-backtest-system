"""Clock jumps across a host pause must not permit late successful publication."""
import pytest
from contextlib import contextmanager

from lqw import timing, worker
from lqw import store as store_module
from lqw.store import Store


def claimed(tmp_path):
    store = Store(tmp_path / "clock-test")
    task = store.enqueue("backtest", {})
    assert store.claim("clock-test")["id"] == task["id"]
    return store, task


def test_publication_checks_shared_continuous_deadline_in_final_transaction(tmp_path, monkeypatch):
    store, task = claimed(tmp_path)
    clock = [100.0]
    monkeypatch.setattr(timing, "continuous_seconds", lambda: clock[0])
    monkeypatch.setattr(worker, "continuous_seconds", lambda: clock[0])
    def dispatch(current, record):
        # Simulates an elapsed-time jump, not a real system sleep.
        clock[0] = 3701.0
        current.publish_result(record["id"], {"id": "too-late"}, kind="run", payload={"status": "completed"}, document_id="too-late")
    monkeypatch.setattr(worker, "_dispatch", dispatch)
    worker.execute_task(store, task["id"], deadline=3700.0)
    assert store.task(task["id"])["status"] == "interrupted"
    assert store.task(task["id"])["error"]["code"] == "TASK_TIMEOUT"
    assert store.task(task["id"])["result"] is None
    assert not store.documents("run")
    assert not store._execution_deadlines


def test_expired_parent_deadline_never_starts_dispatch(tmp_path, monkeypatch):
    store, task = claimed(tmp_path)
    monkeypatch.setattr(timing, "continuous_seconds", lambda: 101.0)
    monkeypatch.setattr(worker, "continuous_seconds", lambda: 101.0)
    monkeypatch.setattr(worker, "_dispatch", lambda *_: pytest.fail("expired work must not execute"))
    worker.execute_task(store, task["id"], deadline=100.0)
    assert store.task(task["id"])["error"]["code"] == "TASK_TIMEOUT"


def test_supervisor_uses_continuous_elapsed_without_monotonic_progress(tmp_path, monkeypatch):
    store, task = claimed(tmp_path)
    values = iter((10.0, 30.0))
    monkeypatch.setattr(worker, "continuous_seconds", lambda: next(values))
    class Child:
        stopped = False
        def poll(self):
            return 0 if self.stopped else None
    child = Child()
    monkeypatch.setattr(worker, "_stop_child", lambda value: setattr(value, "stopped", True))
    worker._monitor(store, task, child, timeout=5, poll_seconds=0)
    assert child.stopped and store.task(task["id"])["error"]["code"] == "TASK_TIMEOUT"


def test_already_exited_child_after_deadline_is_timeout_not_unexplained_crash(tmp_path, monkeypatch):
    store, task = claimed(tmp_path)
    monkeypatch.setattr(worker, "continuous_seconds", lambda: 111.0)
    class Child:
        def poll(self):
            return -14
    worker._monitor(store, task, Child(), timeout=10, deadline=110.0)
    assert store.task(task["id"])["error"]["code"] == "TASK_TIMEOUT"


@pytest.mark.parametrize("phase", ["payload_json", "result_json", "document_insert", "task_update"])
def test_publication_cannot_cross_deadline_during_serialization_or_sql(tmp_path, monkeypatch, phase):
    store, task = claimed(tmp_path)
    clock = [100.0]
    monkeypatch.setattr(timing, "continuous_seconds", lambda: clock[0])
    store._execution_deadlines[task["id"]] = 110.0
    original_canonical = store_module.canonical
    def canonical(value):
        encoded = original_canonical(value)
        if isinstance(value, dict) and value.get("slow_phase") == phase:
            clock[0] = 111.0
        return encoded
    monkeypatch.setattr(store_module, "canonical", canonical)
    connect = store.connect
    class ObservedDatabase:
        def __init__(self, database):
            self.database = database
        def execute(self, sql, parameters=()):
            cursor = self.database.execute(sql, parameters)
            if ((phase == "document_insert" and sql.startswith("INSERT OR IGNORE INTO documents")) or
                    (phase == "task_update" and sql.startswith("UPDATE tasks SET"))):
                clock[0] = 111.0
            return cursor
    @contextmanager
    def observed_connect():
        with connect() as database:
            yield ObservedDatabase(database)
    monkeypatch.setattr(store, "connect", observed_connect)
    store.publish_result(task["id"], {"id": "late-json", "slow_phase": "result_json"}, kind="run",
        payload={"slow_phase": "payload_json"}, document_id="late-json")
    observed = store.task(task["id"])
    assert observed["status"] == "interrupted"
    assert observed["error"]["code"] == "TASK_TIMEOUT"
    assert observed["result"] is None
    assert not store.documents("run")
