"""Real local file locks, fake Keychain and HTTP; never uses paid services."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import threading

import httpx
import pytest

from lqw.ai import DeepSeek, capability
from lqw.ai_budget import AIError, ANCHOR_ACCOUNT, ANCHOR_SERVICE, Budget, KEY_SERVICE
from lqw.store import canonical


class MemoryVault:
    def __init__(self):
        self.items = {}
        self.metadata_entered = threading.Event()
        self.release_metadata = threading.Event()
        self.block_metadata = False

    def get(self, service, account, *, optional=False):
        return self.items.get((service, account))

    def put(self, service, account, value, *, replace=False):
        self.items[service, account] = value

    def has_entry(self, service, account):
        if self.block_metadata:
            self.metadata_entered.set()
            assert self.release_metadata.wait(3), "The test must release its status reader"
        return (service, account) in self.items


@pytest.fixture
def state(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Real OS credential operations or price HTTP forbidden")
    monkeypatch.setattr("lqw.ai_budget.subprocess.run", forbidden)
    monkeypatch.setattr("lqw.ai_budget.ctypes.CDLL", forbidden)
    monkeypatch.setattr("lqw.ai.check_current_price", forbidden)
    vault = MemoryVault()
    budget = Budget(vault)
    budget.initialize(tmp_path / "budget")
    vault.put(KEY_SERVICE, "primary", "SYNTHETIC_CONTENTION_KEY")
    monkeypatch.setattr("lqw.ai.Vault", lambda **kwargs: vault)
    requests = []
    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"model": "deepseek-flash",
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            "choices": [{"finish_reason": "stop", "message": {
                "content": canonical({"synthetic_connection_test": True})}}]})
    client = DeepSeek(budget, price_checker=lambda: {"source": "mock"},
                      transport=httpx.MockTransport(respond))
    return vault, budget, client, requests


PREVIEW = {"purpose": "credential_probe", "messages": [{"role": "user", "content": "synthetic"}]}


def test_sending_survives_status_reader_that_releases_after_first_lock_conflict(state, monkeypatch):
    vault, budget, client, requests = state
    vault.block_metadata = True
    original_flock = fcntl.flock
    conflicts = []
    def tracked_flock(fd, flags):
        try:
            return original_flock(fd, flags)
        except BlockingIOError:
            conflicts.append(True)
            vault.release_metadata.set()
            raise
    monkeypatch.setattr("lqw.ai_budget.fcntl.flock", tracked_flock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        status = pool.submit(capability)
        assert vault.metadata_entered.wait(2)
        sending = pool.submit(client.call, PREVIEW)
        try:
            result = sending.result(timeout=3)
        finally:
            vault.release_metadata.set()
        assert status.result(timeout=2)["enabled"] is True
    assert conflicts and result["status"] == "verified"
    assert len(requests) == 1 and budget.summary()["request_count"] == 1


def test_long_contention_stops_at_five_seconds_without_reservation_or_http(state, monkeypatch):
    vault, budget, client, requests = state
    elapsed = [0.0]
    monkeypatch.setattr("lqw.ai_budget.continuous_seconds", lambda: elapsed[0])
    monkeypatch.setattr("lqw.ai_budget.time.sleep", lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds))
    with Budget(vault).session():
        with pytest.raises(AIError) as raised:
            client.call(PREVIEW)
    assert raised.value.code == "AI_BUSY" and elapsed[0] == 5
    assert not requests and budget.summary()["request_count"] == 0


def test_cancel_during_lock_wait_sends_nothing_and_releases_descriptor(state, monkeypatch):
    vault, budget, client, requests = state
    cancelled = threading.Event()
    monkeypatch.setattr("lqw.ai_budget.time.sleep", lambda _: cancelled.set())
    with Budget(vault).session():
        with pytest.raises(AIError) as raised:
            client.call(PREVIEW, cancelled=cancelled.is_set)
    assert raised.value.code == "AI_CANCELLED" and not requests
    assert budget.summary()["request_count"] == 0


def test_suspend_or_late_release_cannot_send_after_wait_deadline(state, monkeypatch):
    _, budget, client, requests = state
    elapsed, attempts = [0.0], []
    original = fcntl.flock
    def unavailable_once(fd, flags):
        attempts.append(1)
        if len(attempts) == 1:
            raise BlockingIOError
        return original(fd, flags)
    monkeypatch.setattr("lqw.ai_budget.fcntl.flock", unavailable_once)
    monkeypatch.setattr("lqw.ai_budget.continuous_seconds", lambda: elapsed[0])
    monkeypatch.setattr("lqw.ai_budget.time.sleep", lambda _: elapsed.__setitem__(0, 30.0))
    with pytest.raises(AIError) as raised:
        client.call(PREVIEW)
    assert raised.value.code == "AI_BUSY" and len(attempts) == 1 and not requests
    monkeypatch.setattr("lqw.ai_budget.fcntl.flock", original)
    assert budget.summary()["request_count"] == 0


@pytest.mark.parametrize("change,expected", [
    ("rollback", "AI_BUDGET_ROLLBACK"), ("moved", "AI_BUDGET_MOVED"),
    ("closed", "AI_ROUND_CLOSED"), ("key_changed", "AI_KEY_FORMAT"),
    ("request_limit", "AI_REQUEST_LIMIT"), ("money_limit", "AI_BUDGET_LIMIT"),
])
def test_waiter_rechecks_current_anchor_policy_and_key_before_send(state, monkeypatch, tmp_path, change, expected):
    vault, budget, client, requests = state
    conflict = threading.Event()
    original = fcntl.flock
    def tracked(fd, flags):
        try:
            return original(fd, flags)
        except BlockingIOError:
            conflict.set()
            raise
    monkeypatch.setattr("lqw.ai_budget.fcntl.flock", tracked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with Budget(vault).session() as held:
            sending = pool.submit(client.call, PREVIEW)
            assert conflict.wait(2)
            if change in {"rollback", "moved"}:
                anchor = json.loads(vault.items[ANCHOR_SERVICE, ANCHOR_ACCOUNT])
                if change == "rollback":
                    anchor["sha256"] = "0" * 64
                else:
                    new_root = tmp_path / "moved"
                    new_root.mkdir()
                    anchor["path"] = str(new_root.resolve())
                vault.items[ANCHOR_SERVICE, ANCHOR_ACCOUNT] = canonical(anchor)
            else:
                if change == "closed":
                    held[2]["policy"]["closed"] = True
                elif change == "key_changed":
                    held[2]["policy"]["credential_account"] = "candidate-" + "a" * 32
                else:
                    for _ in range(20 if change == "request_limit" else 4):
                        attempt = budget.reserve(held, purpose="synthetic_competitor",
                                                 payload_sha256="synthetic", price_evidence={})
                        if change == "request_limit":
                            budget.settle(held, attempt, usage={"prompt_tokens": 1, "completion_tokens": 1,
                                          "total_tokens": 2}, status="synthetic")
                budget._save(*held)
        with pytest.raises(AIError) as raised:
            sending.result(timeout=3)
    assert raised.value.code == expected and not requests
    assert len(held[2]["attempts"]) == {"request_limit": 20, "money_limit": 4}.get(change, 0)


def test_transport_failure_after_local_wait_is_not_retried(state, monkeypatch):
    vault, budget, _, requests = state
    def fail(request):
        requests.append(request)
        raise httpx.ReadTimeout("synthetic timeout")
    client = DeepSeek(budget, price_checker=lambda: {}, transport=httpx.MockTransport(fail))
    vault.block_metadata = True
    original = fcntl.flock
    def tracked(fd, flags):
        try:
            return original(fd, flags)
        except BlockingIOError:
            vault.release_metadata.set()
            raise
    monkeypatch.setattr("lqw.ai_budget.fcntl.flock", tracked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        status = pool.submit(capability)
        assert vault.metadata_entered.wait(2)
        with pytest.raises(AIError) as raised:
            client.call(PREVIEW)
        assert status.result(timeout=2)["enabled"] is True
    assert raised.value.code == "AI_TIMEOUT"
    assert len(requests) == 1 and budget.summary()["request_count"] == 1


def test_existing_authenticated_session_is_reused_without_reacquiring(state, monkeypatch):
    _, budget, client, requests = state
    with budget.session() as held:
        def forbidden(*args, **kwargs):
            pytest.fail("Authenticated credential operation must not reacquire its own lock")
        monkeypatch.setattr("lqw.ai_budget.fcntl.flock", forbidden)
        assert client.call(PREVIEW, session=held)["status"] == "verified"
        assert len(held[2]["attempts"]) == 1
    assert len(requests) == 1
