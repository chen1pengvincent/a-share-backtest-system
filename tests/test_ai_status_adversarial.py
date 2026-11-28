"""Independent passive/manual status checks; all OS and HTTP boundaries mocked."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import io
import json
import threading
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from lqw.ai import capability
from lqw.ai_budget import (AIError, ANCHOR_ACCOUNT, ANCHOR_SERVICE, Budget, KEY_SERVICE,
                           RESERVE, STATUS_KEYCHAIN_TIMEOUT, Vault, money, vault_helper)
from lqw.app import create_app
from lqw.security import SessionGuard
from lqw.store import Store, canonical


@pytest.fixture(autouse=True)
def no_external_effects(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Real Keychain, helper subprocess, price lookup or model HTTP is forbidden in this audit")
    monkeypatch.setattr("lqw.ai_budget.subprocess.run", forbidden)
    monkeypatch.setattr("lqw.ai_budget.ctypes.CDLL", forbidden)
    monkeypatch.setattr("lqw.ai.check_current_price", forbidden)
    monkeypatch.setattr("lqw.ai.DeepSeek.call", forbidden)
    monkeypatch.setattr("lqw.security.Keychain.status", lambda _: {"configured": False, "status": "mock_missing"})


class MemoryVault:
    def __init__(self, bank, *, interaction_allowed=True, timeout=15):
        self.bank, self.interaction_allowed, self.timeout = bank, interaction_allowed, timeout
        bank.instances.append(self)

    def get(self, service, account, *, optional=False):
        self.bank.calls.append(("get", service, account, self.interaction_allowed))
        if self.bank.anchor_error and service == ANCHOR_SERVICE:
            raise AIError(self.bank.anchor_error, "synthetic protected anchor failure")
        if self.bank.passive_denied and not self.interaction_allowed:
            raise AIError("AI_KEYCHAIN_BLOCKED", "synthetic passive denial")
        if (service, account) not in self.bank.items and not optional:
            raise AIError("AI_KEY_MISSING", "synthetic missing")
        result = self.bank.items.get((service, account))
        if self.bank.second_anchor_mismatch and service == ANCHOR_SERVICE:
            reads = sum(call[0] == "get" and call[1] == ANCHOR_SERVICE for call in self.bank.calls)
            if reads == 2:
                result = canonical({**json.loads(result), "sha256": "0" * 64})
        return result

    def put(self, service, account, value, *, replace=False):
        self.bank.writes.append((service, account))
        self.bank.items[service, account] = value

    def has_entry(self, service, account):
        self.bank.calls.append(("has_entry", service, account, self.interaction_allowed))
        if self.bank.metadata_error:
            raise AIError(self.bank.metadata_error, "synthetic metadata failure")
        return (service, account) in self.bank.items


@pytest.fixture
def bank(tmp_path, monkeypatch):
    state = SimpleNamespace(items={}, calls=[], writes=[], instances=[], anchor_error=None,
                            metadata_error=None, passive_denied=False, second_anchor_mismatch=False)
    state.factory = lambda **kwargs: MemoryVault(state, **kwargs)
    state.budget = Budget(state.factory())
    state.budget.initialize(tmp_path / "budget")
    with state.budget.session() as session:
        state.budget.reserve(session, purpose="independent_synthetic_fixture", payload_sha256="fixture", price_evidence={})
    state.calls.clear(); state.writes.clear(); state.instances.clear()
    monkeypatch.setattr("lqw.ai.Vault", state.factory)
    return state


@contextmanager
def local_client(tmp_path):
    store = Store(tmp_path / "workspace")
    guard = SessionGuard("127.0.0.1:8765")
    # Avoid platform.platform() spawning uname inside the global no-subprocess
    # guard. This fixture supplies environment metadata, not a live system probe.
    with TestClient(create_app(store, guard, environment={"synthetic": True}), base_url=guard.origin) as client:
        response = client.post("/api/v1/session", headers={"Origin": guard.origin}, json={"nonce": guard.bootstrap_nonce})
        client.headers.update({"Origin": guard.origin, "X-CSRF-Token": response.json()["csrf"]})
        yield client, store


def test_passive_status_reads_both_anchors_without_ui_and_reports_actual_nonzero_budget(bank):
    state = capability()
    assert state["budget_status"] == "verified"
    assert state["budget"]["request_count"] == 1
    assert state["budget"]["charged_upper_bound_cny"] == money(RESERVE)
    assert state["key_configured"] is False and state["enabled"] is False
    assert [call[0] for call in bank.calls] == ["get", "get", "has_entry"]
    assert all(call[3] is False for call in bank.calls)
    assert all(v.timeout == STATUS_KEYCHAIN_TIMEOUT <= 1 for v in bank.instances)
    assert not bank.writes


def test_configured_key_is_metadata_only_and_never_disclosed_or_counted(bank):
    marker = "SYNTHETIC_KEY_NOT_A_REAL_SECRET"
    bank.items[KEY_SERVICE, "primary"] = marker
    state = capability()
    assert state["enabled"] is True and state["key_configured"] is True
    assert state["key_readability_verified"] is False
    assert state["budget"]["request_count"] == 1
    assert not any(call[0] == "get" and call[1] == KEY_SERVICE for call in bank.calls)
    assert marker not in canonical(state) and not bank.writes


@pytest.mark.parametrize("code", ["AI_KEYCHAIN_TIMEOUT", "AI_KEYCHAIN_BLOCKED", "AI_KEYCHAIN_UNAVAILABLE", "AI_KEY_MISSING"])
def test_unreadable_anchor_is_unknown_budget_never_missing_key_or_zero(bank, code):
    bank.anchor_error = code
    state = capability()
    assert state["code"] == code and state["enabled"] is False
    assert state["budget"] is None and state["budget_status"] == "unknown"
    assert state["key_configured"] is None and state["key_status"] == "unknown"
    assert not bank.writes


@pytest.mark.parametrize("code", ["AI_KEYCHAIN_TIMEOUT", "AI_KEYCHAIN_BLOCKED"])
def test_metadata_failure_preserves_verified_budget_but_does_not_claim_key_missing(bank, code):
    bank.metadata_error = code
    state = capability()
    assert state["code"] == code and state["budget_status"] == "verified"
    assert state["budget"]["request_count"] == 1
    assert state["key_configured"] is None and state["key_status"] == "unknown"
    assert state["enabled"] is False and not bank.writes


@pytest.mark.parametrize("interactive", [False, True])
def test_second_anchor_and_live_lock_are_not_skipped_for_status(bank, interactive):
    bank.second_anchor_mismatch = True
    state = capability(interactive=interactive)
    assert state["code"] == "AI_BUDGET_ROLLBACK" and state["budget"] is None
    assert len(bank.calls) == 2 and not bank.writes
    bank.second_anchor_mismatch = False; bank.calls.clear()
    with bank.budget.session():
        state = capability(interactive=interactive)
        assert state["code"] == "AI_BUSY" and state["enabled"] is False


def test_passive_helper_requests_for_anchor_and_key_metadata_have_short_bound_and_no_write(monkeypatch):
    calls = []
    def run(args, **kwargs):
        request = json.loads(kwargs["input"])
        calls.append((args, kwargs, request))
        return SimpleNamespace(returncode=0, stdout=canonical({"ok": True, "value": False if request["op"] == "has_entry" else "synthetic-anchor"}).encode())
    monkeypatch.setattr("lqw.ai_budget.subprocess.run", run)
    monkeypatch.setattr("lqw.ai_budget.platform.system", lambda: "Darwin")
    vault = Vault(interaction_allowed=False, timeout=STATUS_KEYCHAIN_TIMEOUT)
    assert vault.get(ANCHOR_SERVICE, ANCHOR_ACCOUNT) == "synthetic-anchor"
    assert vault.has_entry(KEY_SERVICE, "primary") is False
    for args, options, request in calls:
        assert request["interaction_allowed"] is False
        assert options["timeout"] <= 1
        assert "synthetic-anchor" not in " ".join(args)
    with pytest.raises(AIError):
        vault.put(KEY_SERVICE, "primary", "SYNTHETIC_NEVER_WRITTEN")
    assert len(calls) == 2


@pytest.mark.parametrize("error", [OSError("synthetic unavailable helper"), FileNotFoundError("synthetic missing helper")])
def test_helper_start_failure_is_safe_unknown_not_state_exception(monkeypatch, error):
    def fail(*_args, **_kwargs): raise error
    monkeypatch.setattr("lqw.ai_budget.subprocess.run", fail)
    monkeypatch.setattr("lqw.ai_budget.platform.system", lambda: "Darwin")
    state = capability()
    assert state["code"] == "AI_KEYCHAIN_BLOCKED"
    assert state["budget"] is None and state["key_configured"] is None


@pytest.mark.parametrize("op", ["get", "has_entry"])
def test_helper_disables_ui_before_any_native_read(monkeypatch, op):
    order = []
    request = {"op": op, "service": ANCHOR_SERVICE if op == "get" else KEY_SERVICE,
               "account": ANCHOR_ACCOUNT if op == "get" else "primary", "interaction_allowed": False}
    if op == "get": request["optional"] = False
    monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=io.BytesIO(canonical(request).encode())))
    output = io.StringIO(); monkeypatch.setattr("sys.stdout", output)
    monkeypatch.setattr(Vault, "_disable_user_interaction", lambda _: order.append("disable_ui"))
    def read(*_args, **_kwargs): order.append("read"); return False
    monkeypatch.setattr(Vault, "_native_get", read)
    monkeypatch.setattr(Vault, "_native_has_entry", read)
    vault_helper()
    assert order == ["disable_ui", "read"]
    assert json.loads(output.getvalue())["ok"] is True


def test_cannot_disable_ui_means_no_native_read(monkeypatch):
    request = {"op": "get", "service": ANCHOR_SERVICE, "account": ANCHOR_ACCOUNT,
               "optional": False, "interaction_allowed": False}
    monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=io.BytesIO(canonical(request).encode())))
    output = io.StringIO(); monkeypatch.setattr("sys.stdout", output)
    def denied(_): raise AIError("AI_KEYCHAIN_BLOCKED", "synthetic cannot disable interaction")
    monkeypatch.setattr(Vault, "_disable_user_interaction", denied)
    monkeypatch.setattr(Vault, "_native_get", lambda *_a, **_k: pytest.fail("read after failure to disable UI"))
    vault_helper()
    assert json.loads(output.getvalue()) == {"ok": False, "code": "AI_KEYCHAIN_BLOCKED"}


def test_native_metadata_query_passes_null_secret_outputs(monkeypatch):
    calls = []
    class Find:
        def __call__(self, *args): calls.append(args); return 0
    monkeypatch.setattr("lqw.ai_budget.ctypes.CDLL", lambda _path: SimpleNamespace(SecKeychainFindGenericPassword=Find()))
    assert Vault()._native_has_entry(KEY_SERVICE, "primary") is True
    assert calls[0][5:] == (None, None, None)


def test_manual_status_check_requires_session_csrf_and_exact_empty_object(bank, tmp_path):
    with local_client(tmp_path) as (client, store):
        for body, headers in [({}, {"X-CSRF-Token": "wrong"}), ({"interactive": True}, {}), ([], {})]:
            response = client.post("/api/v1/ai/status/check", json=body, headers=headers)
            assert response.status_code in {400, 403}
        assert not bank.calls and not store.tasks()
        bank.passive_denied = True
        assert client.get("/api/v1/state").json()["capabilities"]["ai"]["budget"] is None
        assert client.get("/api/v1/ai/status").json()["budget"] is None
        bank.calls.clear()
        manual = client.post("/api/v1/ai/status/check", json={})
        assert manual.status_code == 200
        state = manual.json()
        assert state["budget"]["request_count"] == 1 and state["key_configured"] is False
        assert state["enabled"] is False
        assert all(call[3] is True for call in bank.calls)
        assert [call[0] for call in bank.calls] == ["get", "get", "has_entry"]
        assert not bank.writes and not store.tasks()
        before = list(bank.calls)
        client.cookies.clear()
        assert client.post("/api/v1/ai/status/check", json={}).status_code == 403
        assert bank.calls == before and not store.tasks()


@pytest.mark.parametrize("mode", ["rollback", "locked"])
def test_explicit_submit_still_uses_real_double_anchor_hash_and_budget_lock(bank, tmp_path, monkeypatch, mode):
    monkeypatch.setattr("lqw.ai_budget.Budget", lambda: bank.budget)
    with local_client(tmp_path) as (client, store):
        preview = store.add_document("ai_preview", {"purpose": "strategy_draft", "text": "synthetic marker"})
        body = {"preview_id": preview["id"], "external_send_confirmed": True}
        if mode == "rollback":
            bank.second_anchor_mismatch = True
            response = client.post("/api/v1/ai/submit", json=body)
            assert response.status_code == 409 and response.json()["error"]["code"] == "AI_BUDGET_ROLLBACK"
            assert len(bank.calls) == 2
        else:
            with bank.budget.session():
                response = client.post("/api/v1/ai/submit", json=body)
                assert response.status_code == 409 and response.json()["error"]["code"] == "AI_BUSY"
        assert all(call[3] is True for call in bank.calls)
        assert not bank.writes and not store.tasks()


@pytest.mark.parametrize("mode", ["slow_open", "closed", "unverified"])
def test_submit_budget_wait_does_not_block_health_and_cannot_bypass_closed_or_unknown(tmp_path, monkeypatch, mode):
    entered, release = threading.Event(), threading.Event()
    calls = []
    def summary(_):
        calls.append(threading.current_thread().name)
        entered.set()
        assert release.wait(3)
        if mode == "unverified": raise AIError("AI_BUDGET_ROLLBACK", "synthetic unverified budget")
        return {"closed": mode == "closed"}
    monkeypatch.setattr(Budget, "summary", summary)
    with local_client(tmp_path) as (client, store):
        preview = store.add_document("ai_preview", {"purpose": "strategy_draft", "text": "synthetic marker"})
        body = {"preview_id": preview["id"], "external_send_confirmed": True}
        invalid = client.post("/api/v1/ai/submit", json={**body, "external_send_confirmed": False})
        assert invalid.status_code == 400 and not calls
        with ThreadPoolExecutor(max_workers=2) as pool:
            submit = pool.submit(client.post, "/api/v1/ai/submit", json=body)
            assert entered.wait(2)
            health = pool.submit(client.get, "/health")
            try:
                assert health.result(timeout=0.5).status_code == 200
                assert not store.tasks()
            finally:
                release.set()
            result = submit.result(timeout=2)
        assert all("worker" in name.lower() for name in calls)
        assert result.status_code == (200 if mode == "slow_open" else 409)
        assert len(store.tasks()) == (1 if mode == "slow_open" else 0)
        if mode == "slow_open":
            retry = client.post("/api/v1/ai/submit", json=body)
            assert retry.json()["task_id"] == result.json()["task_id"]
            assert len(store.tasks()) == 1
