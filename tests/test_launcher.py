"""Exercise launch/reopen control flow without a GUI, socket or real worker."""
import io
import json
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from lqw import launcher
from lqw.store import Store


class FakeSocket:
    def __init__(self):
        self.closed = False

    def bind(self, address):
        assert address[0] == "127.0.0.1"

    def setsockopt(self, *args):
        pass

    def listen(self, _):
        pass

    def getsockname(self):
        return "127.0.0.1", 9871

    def close(self):
        self.closed = True


class FakeWorker:
    def __init__(self, args):
        self.args = args
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        assert self.returncode is not None
        return self.returncode


class LaunchHarness:
    def __init__(self, root):
        self.root = root
        self.store = Store(root)
        self.workers = []
        self.sockets = []
        self.servers = []
        self.run = None
        self.guard = None

    def popen(self, args, **kwargs):
        assert "--worker" in args
        process = FakeWorker(args)
        self.workers.append(process)
        return process

    def socket(self, *_args):
        value = FakeSocket()
        self.sockets.append(value)
        return value

    def open(self, url, **kwargs):
        assert url == "http://127.0.0.1:9871/health"
        return io.BytesIO(json.dumps({"status": "ok", "instance_id": self.store.meta("instance_id")}).encode())

    def server(self, config):
        harness = self
        self.guard = config.app.state.guard
        class Server:
            def run(self, *, sockets):
                harness.servers.append(self)
                assert sockets == harness.sockets
                harness.run()
        return Server()

    def service(self):
        return json.loads((self.root / ".service.json").read_text())

    def reopen(self):
        launcher.serve(self.root, no_browser=True)
        return self.service()["nonce"]


@pytest.fixture
def harness(tmp_path, monkeypatch):
    harness = LaunchHarness(tmp_path / "工作 区")
    monkeypatch.setattr(launcher, "environment_report", lambda _: {"startup_ok": True, "checks": []})
    monkeypatch.setattr(launcher.socket, "socket", harness.socket)
    monkeypatch.setattr(launcher.subprocess, "Popen", harness.popen)
    monkeypatch.setattr(launcher.urllib.request, "build_opener", lambda *_: harness)
    monkeypatch.setattr("lqw.security.Keychain.status", lambda _: {"configured": False, "status": "mock"})
    monkeypatch.setattr(launcher, "_open_chrome", lambda _: (_ for _ in ()).throw(AssertionError("GUI must remain closed")))
    monkeypatch.setattr("uvicorn.Server", harness.server)
    return harness


def wait_until(predicate, *, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.025)
    raise AssertionError("launcher condition did not become true")


def test_repeated_workspace_open_reuses_worker_and_renews_one_use_nonce(harness):
    seen = []
    def run():
        initial = harness.service()["nonce"]
        harness.guard.exchange(initial)
        seen.append(initial)
        for _ in range(2):
            refreshed = harness.reopen()
            assert refreshed not in seen
            harness.guard.exchange(refreshed)
            with pytest.raises(PermissionError):
                harness.guard.exchange(refreshed)
            seen.append(refreshed)
        assert len(harness.workers) == 1
        assert len(harness.servers) == 1
        assert not (harness.root / ".reopen-request").exists()
    harness.run = run
    launcher.serve(harness.root, no_browser=True)
    assert len(seen) == 3
    assert harness.workers[0].terminated
    assert harness.sockets[0].closed
    assert not (harness.root / ".service.json").exists()


def test_open_with_existing_credentials_does_not_enqueue_market_probe(harness, monkeypatch):
    monkeypatch.setattr("lqw.security.Keychain.status", lambda _: {"configured": True})
    def run():
        with harness.store.connect() as db:
            assert db.execute("SELECT COUNT(*) FROM tasks WHERE kind='probe'").fetchone()[0] == 0
    harness.run = run
    launcher.serve(harness.root, no_browser=True)


def test_worker_exit_does_not_disable_reopen_or_create_duplicate_servers(harness):
    def run():
        initial = harness.service()["nonce"]
        harness.guard.exchange(initial)
        harness.workers[0].returncode = 9
        # Let watch() observe the exit before requesting a new launch nonce.
        wait_until(lambda: harness.store.meta("worker_status") is not None)
        refreshed = harness.reopen()
        assert refreshed != initial
        harness.guard.exchange(refreshed)
        assert len(harness.servers) == 1
        assert not (harness.root / ".reopen-request").exists()
        # Recovery is allowed only after the previous worker is dead.
        wait_until(lambda: len(harness.workers) == 2)
        assert harness.workers[0].poll() == 9
        assert harness.workers[1].poll() is None
        refreshed_again = harness.reopen()
        assert refreshed_again not in {initial, refreshed}
        assert len(harness.workers) == 2
    harness.run = run
    launcher.serve(harness.root, no_browser=True)
    assert harness.workers[-1].terminated


def test_exhausted_worker_restarts_leave_reopen_available(harness, monkeypatch):
    original = harness.popen
    def immediately_failed(args, **kwargs):
        process = original(args, **kwargs)
        process.returncode = 9
        return process
    monkeypatch.setattr(launcher.subprocess, "Popen", immediately_failed)
    # Speed only the restart deadlines; the real event wait still yields to
    # the watcher and repeat-open protocol on every pass.
    monkeypatch.setattr(launcher, "time", SimpleNamespace(monotonic=lambda: time.monotonic() * 100, sleep=time.sleep))
    def run():
        initial = harness.service()["nonce"]
        wait_until(lambda: len(harness.workers) == 4)
        time.sleep(.8)
        assert len(harness.workers) == 4  # initial start plus three retries
        refreshed = harness.reopen()
        assert refreshed != initial
        harness.guard.exchange(refreshed)
        assert len(harness.workers) == 4
        assert harness.store.meta("worker_status")["status"] == "stopped"
    harness.run = run
    launcher.serve(harness.root, no_browser=True)


def test_cli_child_receives_absolute_deadline(tmp_path, monkeypatch):
    import lqw.worker
    seen = []
    monkeypatch.setattr("sys.argv", ["lqw", "--workspace", str(tmp_path), "--task", "task-1",
                                   "--worker-lock-fd", "9", "--task-deadline", "1234.5"])
    monkeypatch.setattr(lqw.worker, "execute_task", lambda store, task, **kwargs: seen.append((task, kwargs)))
    with pytest.raises(SystemExit) as exit:
        launcher.main()
    assert exit.value.code == 0
    assert seen == [("task-1", {"lock_fd": 9, "deadline": 1234.5})]


@pytest.mark.parametrize("args", [["--worker", "--once"], ["--daily"]])
def test_cli_busy_worker_exit_code_is_not_silently_successful(tmp_path, monkeypatch, args):
    import lqw.worker
    import lqw.scheduler
    monkeypatch.setattr("sys.argv", ["lqw", "--workspace", str(tmp_path), *args])
    monkeypatch.setattr(lqw.worker, "run_worker", lambda *args, **kwargs: 2)
    monkeypatch.setattr(lqw.scheduler, "enqueue_daily", lambda *_: {"queued": []})
    with pytest.raises(SystemExit) as exit:
        launcher.main()
    assert exit.value.code == 2


@pytest.mark.parametrize("web", [True, False])
def test_periodic_v04_checks_belong_to_single_worker(harness, monkeypatch, web):
    def duplicate(*args, **kwargs):
        pytest.fail("A second monitor was started outside the workspace worker lock")

    monkeypatch.setattr("lqw.v04_scheduler.start_monitor", duplicate)
    previous = harness.store.enqueue("data_collect", {"label": "prior unconfirmed task"})
    legacy = []
    monkeypatch.setattr("lqw.scheduler.enqueue_daily", lambda store: legacy.append(True))

    def run():
        assert len(harness.workers) == 1
        assert "--worker" in harness.workers[0].args
        assert "--research-only" not in harness.workers[0].args
        assert harness.store.meta("web_held_tasks", []) == ([previous["id"]] if web else [])
        assert legacy == ([] if web else [True])

    harness.run = run
    launcher.serve(harness.root, no_browser=True, web_environment={"startup_ok": True} if web else None)
