"""Independent checks of actual retry API lineage and ledger causality."""
from fastapi.testclient import TestClient

from lqw import v04_scheduler as scheduler
from lqw.app import create_app
from lqw.security import SessionGuard, Keychain
from lqw.store import Store, canonical


def test_real_retry_endpoint_preserves_frozen_payload_and_current_attempt(tmp_path, monkeypatch):
    store = Store(tmp_path)
    original = store.enqueue('v04_update', {'config_id': 'fixed-configuration', 'date': '2026-10-22', 'purpose': 'signal'}, 'original-scheduled-key')
    store.update_task(original['id'], status='failed', error={'code': 'original-failure'})
    guard = SessionGuard('127.0.0.1:8765')
    monkeypatch.setattr(Keychain, 'status', lambda _: {'configured': False, 'status': 'mock'})
    with TestClient(create_app(store, guard), base_url=guard.origin) as api:
        response = api.post('/api/v1/session', headers={'Origin': guard.origin}, json={'nonce': guard.bootstrap_nonce})
        api.headers.update({'Origin': guard.origin, 'X-CSRF-Token': response.json()['csrf']})
        first = api.post('/api/v1/tasks/' + original['id'] + '/retry', json={})
        assert first.status_code == 200
        first_id = first.json()['task_id']
        store.update_task(first_id, status='interrupted')
        second = api.post('/api/v1/tasks/' + first_id + '/retry', json={})
        assert second.status_code == 200
        second_id = second.json()['task_id']
        store.update_task(second_id, status='succeeded')
        assert api.post('/api/v1/tasks/' + second_id + '/retry', json={}).status_code == 400
    selected = scheduler._task_for_key(Store(tmp_path), 'original-scheduled-key')
    assert selected['id'] == second_id and selected['status'] == 'succeeded'
    assert selected['verified_retry_chain'] == [original['id'], first_id, second_id]
    assert {k: v for k, v in selected['payload'].items() if k not in {'technical_retry_of', 'root_task_id'}} == original['payload']
    assert store.task(original['id'])['status'] == 'failed'
    assert len(store.tasks()) == 3


def test_child_inserted_before_its_claimed_parent_cannot_override_current_attempt(tmp_path):
    store = Store(tmp_path)
    original = store.enqueue('v04_execute', {'account_id': 'fixed-account', 'dataset_id': 'fixed-data', 'date': '2026-10-23'}, 'original-scheduled-key')
    store.update_task(original['id'], status='failed')
    child = store.enqueue('v04_execute', {**original['payload'], 'root_task_id': original['id'], 'technical_retry_of': 'not-yet-created'})
    store.update_task(child['id'], status='succeeded')
    parent = store.enqueue('v04_execute', {**original['payload'], 'root_task_id': original['id'], 'technical_retry_of': original['id']})
    store.update_task(parent['id'], status='failed')
    # Reproduce a migrated ledger claiming an impossible dependency without
    # relying on timestamps that a source machine could reorder.
    payload = {**child['payload'], 'technical_retry_of': parent['id']}
    with store.connect() as db:
        db.execute('UPDATE tasks SET payload=? WHERE id=?', (canonical(payload), child['id']))
    selected = scheduler._task_for_key(store, 'original-scheduled-key')
    assert selected['id'] == parent['id'] and selected['status'] == 'failed'
    assert selected['verified_retry_chain'] == [original['id'], parent['id']]
