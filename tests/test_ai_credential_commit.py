"""Credential activation must retain a validated probe through readers/crashes.

All credentials, provider responses and Keychain operations are synthetic.
"""
from contextlib import ExitStack
from copy import deepcopy
import threading

import pytest

from lqw.ai_budget import AIError, Budget, KEY_SERVICE
from lqw.ai_workflow import execute_ai, stage_key
from lqw.store import Store
from test_ai import FakeVault, client_for, envelope


@pytest.fixture
def credential_case(tmp_path):
    budget = Budget(FakeVault())
    budget.initialize(tmp_path / "budget")
    budget.vault.put(KEY_SERVICE, "primary", "SYNTHETIC_OLD_KEY")
    account = stage_key("SYNTHETIC_NEW_KEY", budget)
    store = Store(tmp_path / "workspace")
    task = store.enqueue("ai_credential", {"candidate_account": account})
    store.claim("synthetic-worker")
    return budget, store, task, account


def test_status_reader_cannot_take_budget_between_probe_and_activation(credential_case):
    budget, store, task, account = credential_case
    requests = []
    client = client_for(budget, envelope({"synthetic_connection_test": True}), requests=requests)
    call = client.call
    observed = []
    with ExitStack() as stack:
        def call_with_interleaving_reader(*args, **kwargs):
            result = call(*args, **kwargs)
            try:
                # This is an independent status reader trying immediately after
                # the paid call returns, before workflow activation begins.
                stack.enter_context(Budget(budget.vault).session())
                observed.append("reader_acquired")
            except AIError as exc:
                assert exc.code == "AI_BUSY"
                observed.append("reader_deferred")
            return result

        client.call = call_with_interleaving_reader
        execute_ai(store, store.task(task["id"]), client=client)
    assert store.task(task["id"])["status"] == "succeeded"
    assert observed == ["reader_deferred"]
    assert len(requests) == 1 and budget.summary()["request_count"] == 1
    with budget.session() as session:
        assert session[2]["policy"]["credential_account"] == account


def fail_after_validated_probe(case):
    budget, store, task, account = case
    requests = []
    client = client_for(budget, envelope({"synthetic_connection_test": True}), requests=requests)
    call = client.call

    def crash_after_response(*args, **kwargs):
        call(*args, **kwargs)
        raise OSError("synthetic process failure before activation")

    client.call = crash_after_response
    with pytest.raises(OSError):
        execute_ai(store, store.task(task["id"]), client=client)
    store.publish_result(task["id"], None, status="interrupted")
    assert len(requests) == 1
    with budget.session() as session:
        assert session[2]["policy"]["credential_account"] == "primary"
        assert len(session[2]["attempts"]) == 1
        assert session[2]["attempts"][0]["status"] == "validated"
    return requests


def retry_task(store, original, account):
    retry = store.enqueue("ai_credential", {"candidate_account": account, "root_task_id": original["id"],
                                            "manual_retry_count": 1})
    store.claim("synthetic-retry-worker")
    return store.task(retry["id"])


def test_validated_probe_survives_failure_before_activation_without_new_request(credential_case):
    budget, store, task, account = credential_case
    fail_after_validated_probe(credential_case)
    before = deepcopy(budget.summary()["attempts"])
    client = client_for(budget)
    client.call = lambda *_a, **_k: pytest.fail("recovery must not call the model")
    retry = retry_task(store, task, account)
    execute_ai(store, retry, client=client)
    result = store.task(retry["id"])
    assert result["status"] == "succeeded"
    assert result["result"]["status"] == "validation_reconciled"
    assert result["result"]["api_request_performed"] is False
    assert budget.summary()["attempts"] == before
    with budget.session() as session:
        assert session[2]["policy"]["credential_account"] == account
        assert session[2]["policy"]["credential_changes"][0]["ai_attempt_id"] == before[0]["id"]


@pytest.mark.parametrize("field", ["candidate_account", "workspace_id", "root_task_id"])
def test_validated_receipt_cannot_be_reassigned_to_another_operation(credential_case, field):
    budget, store, task, account = credential_case
    fail_after_validated_probe(credential_case)
    values = {"candidate_account": account, "workspace_id": store.meta("instance_id"), "root_task_id": task["id"]}
    values[field] = {"candidate_account": "candidate-" + "f" * 32,
                     "workspace_id": "another-synthetic-workspace", "root_task_id": "task-" + "f" * 32}[field]
    arguments = {"workspace_id": values["workspace_id"], "root_task_id": values["root_task_id"]}
    assert budget.validated_credential_probe(values["candidate_account"], **arguments) is None
    with pytest.raises(AIError) as caught:
        budget.activate_candidate(values["candidate_account"], attempt_id=budget.summary()["attempts"][0]["id"], **arguments)
    assert caught.value.code == "AI_KEY_NOT_VERIFIED"


def test_closed_round_cannot_activate_pending_validated_key(credential_case):
    budget, store, task, account = credential_case
    fail_after_validated_probe(credential_case)
    budget.close()
    retry = retry_task(store, task, account)
    client = client_for(budget)
    client.call = lambda *_a, **_k: pytest.fail("a closed round cannot call the model")
    with pytest.raises(AIError) as caught:
        execute_ai(store, retry, client=client)
    assert caught.value.code == "AI_ROUND_CLOSED"
    with budget.session() as session:
        assert session[2]["policy"]["credential_account"] == "primary"
        assert len(session[2]["attempts"]) == 1


def test_legacy_validation_without_bound_reference_is_not_reused(credential_case):
    budget, store, task, account = credential_case
    calls = []
    client = client_for(budget, envelope({"synthetic_connection_test": True}), requests=calls)
    preview = {"purpose": "credential_probe", "messages": [{"role": "user", "content": "synthetic probe"}]}
    client.call(preview, candidate_account=account)
    assert budget.validated_credential_probe(account, workspace_id=store.meta("instance_id"),
                                               root_task_id=task["id"]) is None
    execute_ai(store, store.task(task["id"]), client=client)
    assert len(calls) == 2 and budget.summary()["request_count"] == 2
    assert store.task(task["id"])["result"]["api_request_performed"] is True
    assert "credential_operation" not in budget.summary()["attempts"][0]


def test_busy_before_probe_never_spends(credential_case):
    budget, store, task, _ = credential_case
    calls = []
    with Budget(budget.vault).session():
        with pytest.raises(AIError) as caught:
            execute_ai(store, store.task(task["id"]), client=client_for(budget, requests=calls))
        assert caught.value.code == "AI_BUSY"
    assert calls == [] and budget.summary()["request_count"] == 0


def test_session_reuse_rejects_foreign_closed_and_other_thread_context(credential_case):
    budget, _, _, _ = credential_case
    codes = []
    with budget.session() as session:
        with pytest.raises(AIError) as caught:
            with Budget(budget.vault).use_session(session):
                pytest.fail("foreign Budget accepted a live session")
        assert caught.value.code == "AI_BUDGET_SESSION"

        def other_thread():
            try:
                with budget.use_session(session):
                    codes.append("unsafe")
            except AIError as exc:
                codes.append(exc.code)

        thread = threading.Thread(target=other_thread)
        thread.start(); thread.join(2)
        assert not thread.is_alive() and codes == ["AI_BUDGET_SESSION"]
    with pytest.raises(AIError) as caught:
        with budget.use_session(session):
            pytest.fail("closed session was accepted")
    assert caught.value.code == "AI_BUDGET_SESSION"


@pytest.mark.parametrize("status", ["AI_PROBE_FORMAT", "response_received", "reserved_unknown_usage"])
def test_unvalidated_or_tampered_receipt_never_activates(credential_case, status):
    budget, store, task, account = credential_case
    fail_after_validated_probe(credential_case)
    with budget.session() as session:
        attempt = session[2]["attempts"][0]
        attempt["status"] = status
        budget._save(*session)
        attempt_id = attempt["id"]
    with pytest.raises(AIError) as caught:
        budget.activate_candidate(account, workspace_id=store.meta("instance_id"),
                                  root_task_id=task["id"], attempt_id=attempt_id)
    assert caught.value.code == "AI_KEY_NOT_VERIFIED"


def test_reference_binding_does_not_disclose_key_or_authorize_foreign_attempt(credential_case):
    budget, store, task, account = credential_case
    fail_after_validated_probe(credential_case)
    from lqw.store import canonical
    summary = budget.summary()
    assert "SYNTHETIC_NEW_KEY" not in canonical(summary) and "SYNTHETIC_OLD_KEY" not in canonical(summary)
    with pytest.raises(AIError) as caught:
        budget.activate_candidate(account, workspace_id=store.meta("instance_id"),
                                  root_task_id=task["id"], attempt_id="ai-" + "f" * 32)
    assert caught.value.code == "AI_KEY_NOT_VERIFIED"
