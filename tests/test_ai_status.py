"""Passive status and explicit verification, with every Keychain access mocked."""
import asyncio
import io
import json
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from lqw.ai import capability
from lqw.ai_budget import (AIError, ANCHOR_ACCOUNT, ANCHOR_SERVICE, Budget,
                           KEY_SERVICE, RESERVE, STATUS_KEYCHAIN_TIMEOUT, Vault,
                           money, vault_helper)
from lqw.app import create_app
from lqw.security import Keychain, SessionGuard
from lqw.store import Store, canonical
from test_ai import FakeVault
from test_app import client


@pytest.fixture
def status_budget(tmp_path, monkeypatch):
    vault = FakeVault()
    budget = Budget(vault)
    budget.initialize(tmp_path / "budget")
    vault.put(KEY_SERVICE, "primary", "SYNTHETIC_SECRET_ONLY")
    supplied = []
    monkeypatch.setattr("lqw.ai.Budget", lambda vault: supplied.append(vault) or budget)
    return budget, supplied


def test_passive_status_keeps_actual_usage_and_double_anchor_checks(status_budget):
    budget, supplied = status_budget
    with budget.session() as session:
        budget.reserve(session, purpose="mock", payload_sha256="synthetic", price_evidence={})
    reads = []
    get = budget.vault.get
    budget.vault.get = lambda service, account, **kw: reads.append((service, account)) or get(service, account, **kw)
    state = capability()
    assert state["budget"]["request_count"] == 1
    assert state["budget"]["charged_upper_bound_cny"] == money(RESERVE)
    assert state["budget_status"] == "verified" and state["key_status"] == "configured"
    assert reads == [(ANCHOR_SERVICE, ANCHOR_ACCOUNT)] * 2
    assert supplied[0].interaction_allowed is False
    assert supplied[0].timeout == STATUS_KEYCHAIN_TIMEOUT <= 1
    assert "SYNTHETIC_SECRET_ONLY" not in canonical(state)


@pytest.mark.parametrize("code", ["AI_KEYCHAIN_TIMEOUT", "AI_KEYCHAIN_BLOCKED", "AI_KEY_MISSING"])
def test_unreadable_anchor_is_unknown_not_zero_or_missing_key(status_budget, code):
    budget, _ = status_budget
    def failed(*_args, **_kwargs):
        raise AIError(code, "PRIVATE_OS_DIAGNOSTIC")
    budget.vault.get = failed
    state = capability()
    assert state["enabled"] is False
    assert state["budget"] is None and state["budget_status"] == "unknown"
    assert state["key_configured"] is None and state["key_status"] == "unknown"
    assert state["code"] == code
    assert "PRIVATE_OS_DIAGNOSTIC" not in canonical(state)


def test_metadata_denial_preserves_verified_budget(status_budget):
    budget, _ = status_budget
    def denied(*_args):
        raise AIError("AI_KEYCHAIN_BLOCKED", "denied")
    budget.vault.has_entry = denied
    state = capability()
    assert state["budget_status"] == "verified" and state["budget"]["request_count"] == 0
    assert state["key_configured"] is None and state["key_status"] == "unknown"
    assert state["enabled"] is False


def test_manual_check_retains_active_vault_defaults_and_never_reads_key(status_budget):
    budget, supplied = status_budget
    reads = []
    get = budget.vault.get
    budget.vault.get = lambda service, account, **kw: reads.append((service, account)) or get(service, account, **kw)
    assert capability(interactive=True)["budget_status"] == "verified"
    assert supplied[0].interaction_allowed is True and supplied[0].timeout == 15
    assert reads == [(ANCHOR_SERVICE, ANCHOR_ACCOUNT)] * 2


def test_passive_get_and_metadata_use_bounded_child_and_no_secret_argv(monkeypatch):
    calls = []
    def run(args, **kwargs):
        body = json.loads(kwargs["input"])
        calls.append((args, kwargs, body))
        return subprocess.CompletedProcess(args, 0, canonical({"ok": True, "value": True if body["op"] == "has_entry" else "anchor"}).encode(), b"")
    monkeypatch.setattr("lqw.ai_budget.platform.system", lambda: "Darwin")
    monkeypatch.setattr("lqw.ai_budget.subprocess.run", run)
    vault = Vault(interaction_allowed=False, timeout=STATUS_KEYCHAIN_TIMEOUT)
    assert vault.get(ANCHOR_SERVICE, ANCHOR_ACCOUNT) == "anchor"
    assert vault.has_entry(KEY_SERVICE, "primary") is True
    for args, kwargs, body in calls:
        assert "--ai-vault-helper" in args and "-w" not in args
        assert kwargs["timeout"] == STATUS_KEYCHAIN_TIMEOUT <= 1
        assert body["interaction_allowed"] is False
    assert calls[1][2] == {"op": "has_entry", "service": KEY_SERVICE, "account": "primary", "interaction_allowed": False}
    with pytest.raises(AIError):
        vault.put(KEY_SERVICE, "primary", "MUST_NOT_WRITE")
    assert len(calls) == 2


@pytest.mark.parametrize("failure", [OSError("PRIVATE_SENTINEL"), subprocess.TimeoutExpired("private", 1, output=b"PRIVATE_SENTINEL")])
def test_passive_helper_failures_are_safe_unknown_errors(monkeypatch, failure):
    def fail(*_args, **_kwargs):
        raise failure
    monkeypatch.setattr("lqw.ai_budget.subprocess.run", fail)
    with pytest.raises(AIError) as caught:
        Vault(interaction_allowed=False, timeout=1).has_entry(KEY_SERVICE, "primary")
    assert caught.value.code in {"AI_KEYCHAIN_TIMEOUT", "AI_KEYCHAIN_BLOCKED"}
    assert "PRIVATE_SENTINEL" not in str(caught.value)


def test_helper_disables_interaction_before_metadata_and_never_gets_secret(monkeypatch):
    events = []
    monkeypatch.setattr(Vault, "_disable_user_interaction", lambda self: events.append("disable"))
    monkeypatch.setattr(Vault, "_native_has_entry", lambda self, *args: events.append("metadata") or True)
    monkeypatch.setattr(Vault, "_native_get", lambda *args, **kwargs: pytest.fail("metadata check read secret"))
    raw = canonical({"op": "has_entry", "service": KEY_SERVICE, "account": "primary", "interaction_allowed": False}).encode()
    output = io.StringIO()
    monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=io.BytesIO(raw)))
    monkeypatch.setattr("sys.stdout", output)
    vault_helper()
    assert events == ["disable", "metadata"]
    assert json.loads(output.getvalue()) == {"ok": True, "value": True}


def test_native_passive_calls_match_process_local_and_metadata_contract(monkeypatch):
    library = MagicMock()
    library.SecKeychainSetUserInteractionAllowed.return_value = 0
    library.SecKeychainFindGenericPassword.return_value = 0
    monkeypatch.setattr("lqw.ai_budget.platform.system", lambda: "Darwin")
    monkeypatch.setattr("lqw.ai_budget.ctypes.CDLL", lambda _: library)
    vault = Vault()
    vault._disable_user_interaction()
    assert vault._native_has_entry(KEY_SERVICE, "primary") is True
    library.SecKeychainSetUserInteractionAllowed.assert_called_once_with(False)
    assert library.SecKeychainFindGenericPassword.call_args.args[-3:] == (None, None, None)
    library.SecKeychainItemFreeContent.assert_not_called()
    library.SecKeychainSetAccess.assert_not_called()


def test_only_explicit_csrf_protected_empty_post_enables_manual_check(client, monkeypatch):
    api, store, _ = client
    modes = []
    monkeypatch.setattr("lqw.ai.capability", lambda *, interactive=False: modes.append(interactive) or {"enabled": False})
    assert api.get("/api/v1/ai/status").status_code == 200
    assert api.get("/api/v1/state").status_code == 200
    assert modes == [False, False]
    assert api.post("/api/v1/ai/status/check", json={}, headers={"X-CSRF-Token": ""}).status_code == 403
    assert api.post("/api/v1/ai/status/check", json={"interactive": True}).status_code == 400
    assert modes == [False, False]
    assert api.post("/api/v1/ai/status/check", json={}).status_code == 200
    assert modes == [False, False, True] and store.tasks() == []


@pytest.mark.parametrize("route", ["/api/v1/ai/submit", "/api/v1/ai/status/check"])
def test_keychain_waits_leave_same_event_loop_health_responsive(tmp_path, monkeypatch, route):
    store = Store(tmp_path / "workspace")
    guard = SessionGuard("127.0.0.1:8765")
    app = create_app(store, guard)
    preview = store.add_document("ai_preview", {"purpose": "strategy_draft", "user_text": "合成预览"})
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    def slow(*_args, **_kwargs):
        started.set()
        release.wait(3)
        finished.set()
        return {"closed": False, "enabled": False}
    monkeypatch.setattr(Budget, "summary", slow)
    monkeypatch.setattr("lqw.ai.capability", slow)
    monkeypatch.setattr(Keychain, "status", lambda _: {"configured": False})
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=guard.origin) as api:
            session = await api.post("/api/v1/session", json={"nonce": guard.bootstrap_nonce}, headers={"Origin": guard.origin})
            api.headers.update({"Origin": guard.origin, "X-CSRF-Token": session.json()["csrf"]})
            body = {"preview_id": preview["id"], "external_send_confirmed": True} if route.endswith("submit") else {}
            pending = asyncio.create_task(api.post(route, json=body))
            try:
                assert await asyncio.to_thread(started.wait, 2)
                assert not finished.is_set(), "budget check blocked the ASGI event loop"
                health = await asyncio.wait_for(api.get("/health"), timeout=0.5)
                assert health.status_code == 200 and not finished.is_set()
            finally:
                release.set()
                response = await pending
            assert response.status_code == 200
    asyncio.run(scenario())
    assert len(store.tasks()) == (1 if route.endswith("submit") else 0)
