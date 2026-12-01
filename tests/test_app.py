from pathlib import Path
import json

import pytest

from fastapi.testclient import TestClient
from lqw.app import create_app
from lqw.security import SessionGuard, Keychain
from lqw.store import Store


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(Keychain, "status", lambda _: {"configured": False, "status": "mock"})
    store = Store(tmp_path / "工作 区")
    guard = SessionGuard("127.0.0.1:8765")
    app = create_app(store, guard)
    with TestClient(app, base_url=guard.origin) as client:
        response = client.post("/api/v1/session", headers={"Origin": guard.origin}, json={"nonce": guard.bootstrap_nonce})
        assert response.status_code == 200
        client.headers.update({"Origin": guard.origin, "X-CSRF-Token": response.json()["csrf"]})
        yield client, store, guard


def test_session_cookie_private_and_state(client):
    api, store, guard = client
    assert api.get("/api/v1/state").status_code == 200
    assert api.get("/api/v1/session").json()["csrf"]
    assert api.post("/api/v1/session", json={"nonce": guard.bootstrap_nonce}).status_code == 403


def test_phase1_network_entry_points_block_before_queue_or_credentials(client, monkeypatch):
    api,store,_=client
    store.set_meta('historical_data_mode',True)
    monkeypatch.setattr('lqw.data.TushareClient.__init__',lambda *a,**k: (_ for _ in ()).throw(AssertionError('network client must not be created')))
    for path,body in [('/connections/probe',{}),('/data/sample',{}),('/data/collect',{'config':{'start_date':'2024-01-02','end_date':'2024-01-02'}}),('/credentials/tushare',{'token':'unused-placeholder'})]:
        response=api.post('/api/v1'+path,json=body)
        assert response.status_code==409,response.text
        assert response.json()['error']['code']=='historical_network_requires_update'
    assert store.tasks()==[]
    assert api.get('/api/v1/state').json()['workspace']['historical_data_mode'] is True
    from lqw.worker import _dispatch
    from lqw.contracts import ResearchBlocked
    for kind in ('probe','data_sample','data_collect','daily'):
        with pytest.raises(ResearchBlocked) as exc:
            _dispatch(store,{'kind':kind,'payload':{}})
        assert exc.value.code=='historical_network_requires_update'


@pytest.mark.parametrize("headers", [{"Origin": "https://evil.example"}, {"Origin": "null"}, {"Host": "127.0.0.1:8765.evil"}, {"Host": "localhost:8765"}, {b"X-CSRF-Token": b"\xff"}, {"X-CSRF-Token": ""}])
def test_cross_site_never_enqueues(client, headers):
    api, store, _ = client
    response = api.post("/api/v1/demo", json={}, headers=headers)
    assert response.status_code == 403
    assert store.tasks() == []


def test_simple_form_and_body_errors_do_not_echo(client):
    api, store, _ = client
    sentinel = "SECRET_SENTINEL_98765"
    response = api.post("/api/v1/credentials/tushare", content="token=" + sentinel, headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert response.status_code == 415
    assert sentinel not in response.text
    response = api.post("/api/v1/credentials/tushare", content='{"token": "' + sentinel, headers={"Content-Type": "application/json"})
    assert response.status_code == 400
    assert sentinel not in response.text
    assert api.post("/api/v1/demo", content='{"x":1,"x":2}', headers={"Content-Type": "application/json"}).status_code == 400


def test_immutable_strategy_and_task(client):
    api, store, _ = client
    body = {"name": "独立策略", "spec": {"strategy": {"kind": "buy_hold", "weights": {"DEMO_SH": "1"}}}}
    first = api.post("/api/v1/strategies", json=body)
    assert first.status_code == 200, first.text
    assert api.post("/api/v1/strategies", json=body).json()["id"] == first.json()["id"]
    body["spec"]["strategy"]["weights"] = {"DEMO_SH": "0.5"}
    assert api.post("/api/v1/strategies", json=body).json()["id"] != first.json()["id"]
    task = api.post("/api/v1/demo", json={}).json()["task_id"]
    assert api.post("/api/v1/demo", json={}).json()["task_id"] == task
    assert api.post(f"/api/v1/tasks/{task}/cancel", json={}).json()["status"] == "cancelled"


def test_unknown_strategy_parameter_rejected(client):
    api, *_ = client
    response = api.post("/api/v1/strategies", json={"name": "bad", "spec": {"strategy": {"kind": "buy_hold", "weight": {"A": 1}}}})
    assert response.status_code == 409


def test_arbitrary_prose_stays_draft(client):
    api, *_ = client
    draft = api.post("/api/v1/strategy-drafts", json={"text": "牛市抄底，熊市逃顶"}).json()
    assert draft["unresolved"] and draft["requires_confirmation"]
    response = api.post("/api/v1/strategies", json={"name": "bad", "draft_id": draft["id"], "semantics_confirmed": True, "spec": {"strategy": {"kind": "buy_hold", "weights": {"A": "1"}}}})
    assert response.status_code == 400


def test_python_save_does_not_execute(client, tmp_path):
    api, *_ = client
    marker = tmp_path / "should-not-exist"
    response = api.post("/api/v1/strategies", json={"name": "python", "spec": {"strategy": {"kind": "python", "source": f"open({str(marker)!r}, 'w').write('executed')", "trusted_code_ack": True}}})
    assert response.status_code == 200
    assert not marker.exists()


def test_no_paid_or_schedule_activation(client):
    api, store, _ = client
    assert api.post("/api/v1/settings", json={"ai_enabled": True}).status_code == 400
    assert api.post("/api/v1/settings", json={"schedule_enabled": True}).status_code == 400
    assert store.meta("settings")["ai_enabled"] is False


def test_large_input_validation_is_queued_and_corruption_still_blocks_publication(client, tmp_path, monkeypatch):
    from lqw import multiyear_inputs, worker
    api, store, _ = client
    source = tmp_path / 'frozen-input'
    source.mkdir()
    (source / 'manifest.json').write_text('{"schema_version":"lqw-multiyear-inputs-v1","id":"wrong"}')
    calls = []
    original = multiyear_inputs.check_bundle
    def observed(path):
        calls.append(path)
        return original(path)
    monkeypatch.setattr(multiyear_inputs, 'check_bundle', observed)
    response = api.post('/api/v1/data/daily-research', json={'path': str(source)})
    assert response.status_code == 200
    task_id = response.json()['task_id']
    assert store.task(task_id)['status'] == 'queued' and calls == []
    assert api.get('/api/v1/state').status_code == 200
    assert store.claim('test-large-input')['id'] == task_id
    worker.execute_task(store, task_id)
    assert len(calls) == 1
    assert store.task(task_id)['status'] == 'blocked'
    assert store.task(task_id)['error']['code'] == 'ACCOUNT_OR_RESEARCH_BLOCKED'
    assert not (store.root / 'daily-inputs').exists()
    assert store.documents('snapshot') == []


def multiyear_backtest_request(store, tmp_path, monkeypatch):
    from lqw.multiyear_inputs import import_and_normalize,check_bundle
    from lqw import historical_data
    from lqw.daily_contract import baseline_spec
    from tests.market_bundle_fixture import build
    path=build(tmp_path/'input')
    # This synthetic fixture isolates the existing dispatch contract. The real
    # admission boundary is separately tested with unregistered and real inputs.
    manifest=check_bundle(path)[0]
    monkeypatch.setattr(historical_data,'LEGACY_MANIFESTS',historical_data.LEGACY_MANIFESTS | {manifest['id']})
    imported = import_and_normalize(store,path)
    snapshot = store.get_document(imported['snapshot_id'])
    strategy = store.add_document('strategy', {'spec': baseline_spec(snapshot['daily_research'])})
    return {'strategy_id': strategy['id'], 'snapshot_id': snapshot['id']}, snapshot


@pytest.mark.parametrize('corrupt', [False, True])
def test_multiyear_backtest_queues_before_replay_and_worker_checks_sources(client, tmp_path, monkeypatch, corrupt):
    from lqw import multiyear_inputs, worker
    api, store, _ = client
    body, snapshot = multiyear_backtest_request(store, tmp_path,monkeypatch)
    calls = []
    original = multiyear_inputs._compile_checked
    def observed(path,checked):
        calls.append(path)
        return original(path,checked)
    monkeypatch.setattr(multiyear_inputs, '_compile_checked', observed)
    if corrupt:
        source = store.root / 'daily-inputs' / snapshot['source']['input_manifest_sha256'] / 'proof.txt'
        source.write_text('Changed after import; the worker must reject this.')
        monkeypatch.setattr(worker, 'run_backtest', lambda *_a, **_k: pytest.fail('unqualified data reached the engine'))
    response = api.post('/api/v1/backtests', json=body)
    assert response.status_code == 200, response.text
    task_id = response.json()['task_id']
    assert calls == [] and store.task(task_id)['status'] == 'queued'
    assert api.get('/api/v1/state').status_code == 200
    assert store.claim('test-multiyear-dispatch')['id'] == task_id
    worker.execute_task(store, task_id)
    assert len(calls) == (0 if corrupt else 1)
    assert store.task(task_id)['status'] == ('blocked' if corrupt else 'succeeded')
    if corrupt:
        assert store.documents('run') == []
        assert not (store.root / 'research-details').exists()
    else:
        assert len(store.documents('run')) == 1


@pytest.mark.parametrize('field,value', [
    ('source', None), ('source', []), ('source.daily_input_id', 'different'),
    ('source.input_manifest_sha256', '../outside'), ('source.input_manifest_sha256', 'f' * 64),
    ('source.input_kind', 'unknown'), ('quality.complete', 1), ('quality.complete', 'true'),
    ('quality', None), ('daily_research.plan_sha256', 'f' * 64),
])
def test_multiyear_backtest_metadata_rejects_before_queue(client, tmp_path, monkeypatch,field, value):
    api, store, _ = client
    body, snapshot = multiyear_backtest_request(store, tmp_path,monkeypatch)
    changed = {k: v for k, v in snapshot.items() if k not in {'id', 'kind', 'created_at'}}
    if '.' in field:
        parent, child = field.split('.')
        changed[parent][child] = value
    else:
        changed[field] = value
    body['snapshot_id'] = store.add_document('snapshot', changed)['id']
    assert api.post('/api/v1/backtests', json=body).status_code == 409
    assert store.tasks() == []


@pytest.mark.parametrize('parameters', [
    {'start_date': '2012-01-01'}, {'end_date': '2026-10-09'}, {'decision_time': '14:59'},
    {'initial_cash': True}, {'skip_qualification': True},
])
def test_multiyear_backtest_invalid_parameters_never_queue(client, tmp_path, monkeypatch,parameters):
    api, store, _ = client
    body, _ = multiyear_backtest_request(store, tmp_path,monkeypatch)
    body['parameters'] = parameters
    assert api.post('/api/v1/backtests', json=body).status_code in {400, 409}
    assert store.tasks() == []


def test_multiyear_dispatch_preserves_other_purposes_and_cancellation(client, tmp_path, monkeypatch):
    from lqw import multiyear_inputs
    api, store, _ = client
    body, _ = multiyear_backtest_request(store, tmp_path,monkeypatch)
    monkeypatch.setattr(multiyear_inputs, '_compile_checked', lambda *_: pytest.fail('HTTP admission replayed sources'))
    assert api.post('/api/v1/macro-research', json=body).status_code == 409
    assert store.tasks() == []
    response = api.post('/api/v1/backtests', json=body)
    task_id = response.json()['task_id']
    assert api.post(f'/api/v1/tasks/{task_id}/cancel', json={}).json()['status'] == 'cancelled'
    assert store.claim('cancel-check') is None
    assert store.documents('run') == []


@pytest.mark.parametrize('evidence,contract', [('verified', None), ('research_model', {'schema_version': 'lqw-daily-research-contract-v1'})])
def test_dispatch_keeps_existing_snapshot_review_paths(client, monkeypatch, evidence, contract):
    from lqw import evidence as review
    api, store, _ = client
    strategy = store.add_document('strategy', {'spec': {'strategy': {'kind': 'buy_hold', 'weights': {'A': '1'}}}})
    snapshot = store.add_document('snapshot', {'quality': {'complete': True}, 'evidence': evidence, 'daily_research': contract})
    calls = []
    def deny(_store, _snapshot, *, purpose):
        calls.append(purpose)
        raise review.EvidenceError('original gate still applies')
    monkeypatch.setattr(review, 'require_snapshot_review', deny)
    response = api.post('/api/v1/backtests', json={'strategy_id': strategy['id'], 'snapshot_id': snapshot['id']})
    assert response.status_code == 409 and calls == ['backtest']
    assert store.tasks() == []


def test_replay_frozen_reference_only_and_identity_gate(client):
    from lqw.build_info import build_identity
    api, store, _ = client
    completed = store.add_document("run", {"run_kind": "backtest", "result": {"status": "completed"}, "provenance": build_identity()})
    response = api.post(f"/api/v1/runs/{completed['id']}/replay", json={})
    assert response.status_code == 200
    task = store.task(response.json()["task_id"])
    assert task["kind"] == "replay" and task["payload"] == {"run_id": completed["id"]}
    assert api.post(f"/api/v1/runs/{completed['id']}/replay", json={"parameters": {}}).status_code == 400
    old = store.add_document("run", {"run_kind": "backtest", "result": {"status": "completed"}, "provenance": {"source_sha256": "old"}})
    assert api.post(f"/api/v1/runs/{old['id']}/replay", json={}).status_code == 409
    research = store.add_document("run", {"run_kind": "research", "result": {"status": "completed"}, "provenance": build_identity()})
    assert api.post(f"/api/v1/runs/{research['id']}/replay", json={}).status_code == 400


def test_collection_preallocates_resume_identity_and_rejects_urls(client):
    api, store, _ = client
    first = api.post("/api/v1/data/collect", json={"config": {"start_date": "2024-01-02", "end_date": "2024-01-02"}, "max_requests": 1})
    assert first.status_code == 200
    body = store.task(first.json()["task_id"])["payload"]
    assert body["job_id"].startswith("collect-") and len(body["job_id"]) == 40
    assert body["config"]["benchmark_codes"] == ["000300.SH"]
    assert api.post("/api/v1/data/collect", json={"job_id": body["job_id"], "retry_failed": True}).status_code == 200
    assert api.post("/api/v1/data/collect", json={"job_id": "collect-../../outside"}).status_code == 400
    assert api.post("/api/v1/data/collect", json={"config": {"start_date": "2024-01-02", "end_date": "2024-01-02", "url": "https://evil.test"}}).status_code == 400
    assert api.post("/api/v1/data/collect", json={"job_id": body["job_id"], "max_requests": True}).status_code == 400


def test_labels_and_rolling_require_complete_snapshot(client):
    api, store, _ = client
    bad = store.add_document("snapshot", {"quality": {"complete": False}})
    good = store.add_document("snapshot", {"quality": {"complete": True}, "evidence": "synthetic"})
    for identity, code in ((bad["id"], 409), (good["id"], 200)):
        assert api.post("/api/v1/rolling-research", json={"snapshot_id": identity, "protocol": {"training_mode": "fixed_no_fit"}}).status_code == code
        assert api.post("/api/v1/labels", json={"snapshot_id": identity, "as_of": "2016-12-30", "anchor_start": "2016-12-01", "anchor_end": "2016-12-30"}).status_code == code
    assert api.post("/api/v1/labels", json={"snapshot_id": good["id"], "as_of": "2016-12-30", "anchor_start": "2016-12-01", "anchor_end": "2016-12-30", "horizons": [True]}).status_code == 400


@pytest.mark.parametrize("value", [1, 0, "false", "true", [], {}])
def test_flags_do_not_coerce(client, value):
    api, store, _ = client
    assert api.post("/api/v1/settings", json={"schedule_enabled": value, "ai_enabled": value}).status_code == 400
    assert store.meta("settings")["schedule_enabled"] is False


def test_frozen_collection_normal_api_uses_same_journal_and_offline_seal_needs_no_key(client, monkeypatch):
    from test_research_scope import config, scoped_vendor
    from lqw.ingestion import collect_raw
    from lqw.worker import execute_task
    api, store, _ = client
    cfg = config()
    first = api.post("/api/v1/data/collect", json={"config": cfg, "max_requests": 1})
    assert first.status_code == 200
    task = store.task(first.json()["task_id"])
    assert task["payload"]["job_id"] == "collect-" + cfg["research_scope"]["plan_sha256"][:32]
    store.cancel(task["id"])
    vendor = scoped_vendor()
    with vendor.client() as transport:
        result = collect_raw(store, cfg, client=transport, max_requests=1)
    store.publish_collection(result["manifest_id"])
    monkeypatch.setattr(Keychain, "get", lambda *_: pytest.fail("offline seal must not read a credential"))
    response = api.post("/api/v1/data/collect", json={"job_id": result["job_id"], "offline_seal": True})
    assert response.status_code == 200
    task_id = response.json()["task_id"]
    assert store.claim("offline-test")["id"] == task_id
    execute_task(store, task_id)
    finished = store.task(task_id)
    assert finished["status"] == "succeeded" and finished["result"]["offline_checkpoint_sealed"]
    assert finished["result"]["http_attempts_this_run"] == 0


def test_workspaces_have_separate_cookie_names(tmp_path, monkeypatch):
    monkeypatch.setattr(Keychain, "status", lambda _: {"configured": False, "status": "mock"})
    guard_a, guard_b = SessionGuard("127.0.0.1:8765"), SessionGuard("127.0.0.1:8766")
    a = TestClient(create_app(Store(tmp_path / "a"), guard_a), base_url=guard_a.origin)
    b = TestClient(create_app(Store(tmp_path / "b"), guard_b), base_url=guard_b.origin)
    a.post("/api/v1/session", json={"nonce": guard_a.bootstrap_nonce}, headers={"Origin": guard_a.origin})
    b.cookies = a.cookies
    b.post("/api/v1/session", json={"nonce": guard_b.bootstrap_nonce}, headers={"Origin": guard_b.origin})
    a.cookies = b.cookies
    assert len(a.cookies) == 2
    assert a.get("/api/v1/state").status_code == 200
    assert b.get("/api/v1/state").status_code == 200

def test_ai_preview_scope_no_network_or_key_storage(client, monkeypatch):
    api, store, _ = client
    import lqw.ai
    monkeypatch.setattr(lqw.ai.DeepSeek, "call", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no network for preview")))
    text = "收盘价高于20日均线时仓位50%，否则空仓"
    response = api.post("/api/v1/ai/previews", json={"purpose":"strategy_draft","text":text})
    assert response.status_code == 200
    assert response.json()["user_text"] == text
    assert store.tasks() == []
    bad = api.post("/api/v1/ai/previews", json={"purpose":"strategy_draft","text":text,"token":"SENTINEL"})
    assert bad.status_code == 400 and "SENTINEL" not in bad.text
    fake = store.add_document("run", {"run_kind":"backtest","result":{"evidence":"verified","status":"completed"}})
    assert api.post("/api/v1/ai/previews", json={"purpose":"synthetic_explanation","run_id":fake["id"]}).status_code in {404,409}


def test_ai_submission_requires_confirmation_and_is_idempotent(client, monkeypatch):
    from lqw.ai_budget import Budget
    api, store, _ = client
    monkeypatch.setattr(Budget,"summary", lambda _: {"closed":False})
    preview = api.post("/api/v1/ai/previews",json={"purpose":"strategy_draft","text":"明确样例"}).json()
    body = {"preview_id":preview["id"],"external_send_confirmed":False}
    assert api.post("/api/v1/ai/submit",json=body).status_code == 400
    body["external_send_confirmed"] = True
    a = api.post("/api/v1/ai/submit",json=body).json()
    b = api.post("/api/v1/ai/submit",json=body).json()
    assert a["task_id"] == b["task_id"] and len(store.tasks()) == 1


def test_ai_retry_chain_is_bounded_even_when_reclicking_root(client):
    api, store, _ = client
    task = store.enqueue("ai", {"preview_id":"placeholder"})
    store.claim("mock")
    store.publish_result(task["id"],None,status="failed")
    first = api.post("/api/v1/tasks/"+task["id"]+"/retry",json={}).json()["task_id"]
    for _ in range(3):
        assert api.post("/api/v1/tasks/"+task["id"]+"/retry",json={}).json()["task_id"] == first
    store.claim("mock");store.publish_result(first,None,status="blocked")
    second = api.post("/api/v1/tasks/"+first+"/retry",json={}).json()["task_id"]
    store.claim("mock");store.publish_result(second,None,status="failed")
    assert api.post("/api/v1/tasks/"+second+"/retry",json={}).status_code == 400
    assert len(store.tasks()) == 3


def test_ai_draft_human_revision_keeps_original_and_never_executes_code(client):
    api, store, _ = client
    original = store.add_document("draft",{"text":"原文","unresolved":["请选择证券"],"uses_cloud_ai":True})
    route = "/api/v1/strategy-drafts/"+original["id"]+"/resolve"
    spec = {"strategy":{"kind":"moving_average","weights":{"DEMO_SH":"0.5"},"lookback":20,"price_basis":"raw"}}
    assert api.post(route,json={"spec":spec,"semantics_confirmed":False}).status_code == 400
    corrected = api.post(route,json={"spec":spec,"semantics_confirmed":True})
    assert corrected.status_code == 200
    assert corrected.json()["parent_draft_id"] == original["id"]
    assert corrected.json()["original_unresolved"] == ["请选择证券"]
    assert store.get_document(original["id"])["unresolved"] == ["请选择证券"]
    assert api.post(route,json={"spec":{"strategy":{"kind":"python","source":"raise Exception()"}},"semantics_confirmed":True}).status_code == 400
    assert store.documents("strategy") == []


def test_draft_confirmation_cannot_be_reused_for_changed_spec(client):
    api, store, _ = client
    original_spec = {"strategy":{"kind":"buy_hold","weights":{"DEMO_SH":"0.5"}}}
    draft = store.add_document("draft",{"text":"对DEMO_SH，以50%目标仓位买入并持有；下一交易日开盘执行，只做多，不融资。", "unresolved":[],"suggested_spec":original_spec})
    body = {"name":"confirmed","spec":original_spec,"draft_id":draft["id"],"semantics_confirmed":True}
    assert api.post("/api/v1/strategies",json=body).status_code == 200
    body["spec"] = {"strategy":{"kind":"buy_hold","weights":{"DEMO_SH":"1"}}}
    response = api.post("/api/v1/strategies",json=body)
    assert response.status_code == 400 and response.json()["error"]["code"] == "DRAFT_SPEC_CHANGED"


LOCAL_DRAFT_TEXT = "用合成证券测试，对DEMO_SH，收盘价高于20日均线时目标仓位50%，否则空仓；下一交易日开盘执行，只做多，不融资。"


@pytest.mark.parametrize("changes", [
    {"lookback": 18}, {"weights": {"DEMO_SH": "0.3"}},
    {"weights": {"DEMO_SZ": "0.5"}}, {"weights": {}},
    {"weights": {"DEMO_SH": True}}, {"weights": {"DEMO_SH": "NaN"}},
    {"weights": {"DEMO_SH": "Infinity"}}, {"template": "buy_hold"},
    {"text": LOCAL_DRAFT_TEXT.replace("DEMO_SH", "DEMO_SH、DEMO_SZ"), "weights": {"DEMO_SH": "0.25", "DEMO_SZ": "0.25"}},
    *({"text": LOCAL_DRAFT_TEXT + suffix} for suffix in ["不买入。", "且成交量放大。", "具体证券待定。", "止损5%。"]),
    *({"text": LOCAL_DRAFT_TEXT.replace(before, after)} for before, after in [
        ("高于", "不高于"), ("高于", "高于或等于"), ("否则空仓", "否则不空仓"),
        ("下一交易日", "当日"), ("开盘执行", "收盘执行"), ("不融资", "融资两倍"),
        ("目标仓位50%", "目标仓位不超过50%"), ("20日均线", "不含当日的20日均线")]),
])
def test_local_draft_conflicts_keep_text_without_executable_rule(client, changes):
    api, store, _ = client
    body = {"text": LOCAL_DRAFT_TEXT, "template": "moving_average", "lookback": 20,
            "weights": {"DEMO_SH": "0.5"}, **changes}
    response = api.post("/api/v1/strategy-drafts", json=body)
    assert response.status_code == 200
    draft = response.json()
    assert draft["text"] == body["text"] and draft["unresolved"]
    assert draft["suggested_spec"] is None and draft["requires_confirmation"]
    assert "严格高于" not in draft["preview"]["buy"]
    assert store.tasks() == [] and store.documents("strategy") == []


@pytest.mark.parametrize("weights", [{"DEMO_SH": "0.5"}, {"DEMO_SH": "0.50"}, {"DEMO_SH": 0.5}])
def test_matching_local_draft_can_be_explicitly_adopted_without_execution(client, weights):
    api, store, _ = client
    draft = api.post("/api/v1/strategy-drafts", json={"text": LOCAL_DRAFT_TEXT,
        "template": "moving_average", "lookback": 20, "weights": weights}).json()
    assert draft["unresolved"] == [] and draft["suggested_spec"]["strategy"]["lookback"] == 20
    assert "含 T 日" in draft["preview"]["buy"]
    response = api.post("/api/v1/strategies", json={"name": "explicit local draft",
        "draft_id": draft["id"], "semantics_confirmed": True, "spec": draft["suggested_spec"]})
    assert response.status_code == 200 and store.tasks() == []


@pytest.mark.parametrize("text,days", [(LOCAL_DRAFT_TEXT, 18), (LOCAL_DRAFT_TEXT+"不买入。", 20), ("", 20)])
def test_old_or_imported_unchecked_draft_cannot_reuse_empty_unresolved(client, text, days):
    api, store, _ = client
    spec = {"strategy": {"kind": "moving_average", "lookback": days, "price_basis": "raw", "weights": {"DEMO_SH": "0.5"}}}
    old = store.add_document("draft", {"text": text, "unresolved": [], "suggested_spec": spec, "requires_confirmation": True})
    response = api.post("/api/v1/strategies", json={"name": "old conflict", "draft_id": old["id"], "semantics_confirmed": True, "spec": spec})
    assert response.status_code == 400 and response.json()["error"]["code"] == "DRAFT_TEXT_CONFLICT"
    assert store.documents("strategy") == [] and store.get_document(old["id"])["suggested_spec"] == spec


def test_explicit_human_revision_preserves_conflicting_source_and_can_be_adopted(client):
    api, store, _ = client
    original = api.post("/api/v1/strategy-drafts", json={"text": LOCAL_DRAFT_TEXT,
        "template": "moving_average", "lookback": 18, "weights": {"DEMO_SH": "0.5"}}).json()
    assert original["suggested_spec"] is None and original["unresolved"]
    chosen = {"strategy": {"kind": "moving_average", "lookback": 18, "price_basis": "raw", "weights": {"DEMO_SH": "0.5"}}}
    revised = api.post(f"/api/v1/strategy-drafts/{original['id']}/resolve",
        json={"spec": chosen, "semantics_confirmed": True}).json()
    assert revised["parent_draft_id"] == original["id"] and revised["text"] == LOCAL_DRAFT_TEXT
    assert store.get_document(original["id"])["suggested_spec"] is None
    response = api.post("/api/v1/strategies", json={"name": "deliberate revised rule", "draft_id": revised["id"], "semantics_confirmed": True, "spec": chosen})
    assert response.status_code == 200 and store.tasks() == []


def test_factor_strategy_save_does_not_run_python(client,tmp_path):
    api, store, _ = client
    marker = tmp_path / "factor-executed"
    spec = {"kind":"factor_rules","weights":{"DEMO_SH":"0.5"},"factors":[{"id":"f","kind":"python","source":f"open({str(marker)!r}, 'w').write('bad')", "parameters":{}, "trusted_code_ack":True,"warmup":1,"required_fields":["close"],"history_window":1}],"condition":{"factor":"f","op":">","threshold":"0"}}
    response=api.post("/api/v1/strategies",json={"name":"factor","spec":{"strategy":spec}})
    assert response.status_code == 200, response.text
    assert not marker.exists()


def test_workspace_backup_history_download_and_restore(client, tmp_path):
    import hashlib
    import io
    import zipfile
    from lqw.worker import _dispatch
    from lqw.research_assets import save_version, resolve_asset

    api, store, guard = client
    asset = save_version(store, {"asset_type": "factor", "family_id": "saved-factor",
        "definition": {"name": "备份读回", "kind": "momentum", "window": 5, "price_basis": "raw"}})
    unregistered = store.root / "daily-backtests/run/result/only-in-original.txt"
    unregistered.parent.mkdir(parents=True)
    unregistered.write_text("unregistered run file")
    initial = api.post("/api/v1/migrations/export", json={}).json()
    task_id = initial["task_id"]
    uri = f"/api/v1/migrations/exports/{task_id}/download"
    assert api.get(uri).status_code == 409
    _dispatch(store, store.claim("worker"))
    archive = api.get(uri)
    assert archive.status_code == 200
    assert archive.headers["content-type"] == "application/zip"
    assert archive.headers["content-disposition"].startswith('attachment; filename="workspace-')
    assert hashlib.sha256(archive.content).hexdigest() == store.task(task_id)["result"]["sha256"]
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zip_file:
        assert "workspace.sqlite3" in zip_file.namelist() and "manifest.json" in zip_file.namelist()
        assert not any(name.startswith("daily-backtests/") for name in zip_file.namelist())
    source = tmp_path / "downloaded.lqw.zip"
    source.write_bytes(archive.content)
    restored = api.post("/api/v1/migrations/import", json={"path": str(source)}).json()
    _dispatch(store, store.claim("worker"))
    page = api.get("/api/v1/migrations/tasks?limit=1").json()
    assert page["next_offset"] == 1 and page["latest_export"]["id"] == task_id
    assert page["latest_export"]["download_url"] == uri
    imported = page["tasks"][0]
    assert imported["id"] == restored["task_id"] and imported["kind"] == "import"
    assert imported["result"]["activated"] is False and imported["result"]["schedule_enabled"] is False
    assert imported["result"]["archive_sha256"] == hashlib.sha256(archive.content).hexdigest()
    assert imported["download_url"] is None and imported["result"]["exact_replay_available"] is True
    copy = Store(imported["result"]["path"])
    assert copy.root != store.root and copy.meta("instance_id") == imported["result"]["instance_id"]
    assert resolve_asset(copy, asset["id"])["definition"] == asset["definition"]
    assert not (copy.root / "daily-backtests/run/result/only-in-original.txt").exists()
    # Plenty of newer unrelated jobs must not displace migration history.
    with store.connect() as db:
        db.executemany("INSERT INTO tasks(id,kind,payload,idempotency_key,status,created_at,updated_at) VALUES(?, 'demo', '{}', ?, 'queued', ?, ?)",
                       [(f"other-{i}", f"k-{i}", "2100-01-01", "2100-01-01") for i in range(505)])
    assert not any(task["id"] == task_id for task in store.tasks())
    assert api.get("/api/v1/migrations/tasks?offset=1&limit=1").json()["tasks"][0]["id"] == task_id
    assert api.get("/api/v1/migrations/exports/other-0/download").status_code == 404
    denied = {"Origin": "https://outside.example"}
    assert api.get(uri, headers=denied).status_code == 403
    api.cookies.clear()
    assert api.get(uri).status_code == 403 and api.get("/api/v1/migrations/tasks").status_code == 403


def test_workspace_backup_only_serves_intact_regular_file_from_current_exports(client, tmp_path):
    from lqw.worker import _dispatch
    api, store, _ = client
    old = api.post("/api/v1/migrations/export", json={}).json()["task_id"]
    _dispatch(store, store.claim("worker"))
    task = api.post("/api/v1/migrations/export", json={}).json()["task_id"]
    _dispatch(store, store.claim("worker"))
    path = Path(store.task(task)["result"]["path"])
    uri = f"/api/v1/migrations/exports/{task}/download"
    outside = tmp_path / "elsewhere.lqw.zip"
    path.rename(outside)
    assert api.get(uri).status_code == 404
    path.symlink_to(outside)
    assert api.get(uri).status_code == 404
    history = api.get("/api/v1/migrations/tasks?limit=1").json()
    assert history["tasks"][0]["download_url"] is None and history["latest_export"]["id"] == old
    path.unlink()
    path.write_bytes(bytes(outside.stat().st_size))
    assert api.get(uri).status_code == 409


def test_market_csv_from_registered_panel_without_a_backtest(client, tmp_path):
    import csv
    import io
    from test_data_integrity import make_fixture
    api, store, _ = client
    panel = tmp_path / "selected-panel"
    make_fixture(panel)
    meta = json.loads((panel / "meta.json").read_text())
    meta["benchmarks"] = {"CSI300": {"ts_code": "000300.SH", "rows": [
        {"date": "2020-01-02", "close": "3000.00"}, {"date": "2020-01-06", "close": "3300.125"}]}}
    meta["securities"][0]["name"] = "=external name"
    (panel / "meta.json").write_text(json.dumps(meta))
    api.app.state.daily_backtests.data = panel
    query = {"dataset": meta["dataset_identity"], "kind": "index", "code": "CSI300",
             "start": "2020-01-02", "end": "2020-01-06"}
    route = "/api/v1/workbench/market-csv"
    response = api.get(route, params=query)
    assert response.status_code == 200 and response.content.startswith(b"\xef\xbb\xbf")
    assert response.headers["X-Row-Count"] == "3" and 'index-CSI300-2020-01-02-2020-01-06.csv' in response.headers["content-disposition"]
    def rows(reply):
        return list(csv.DictReader(io.StringIO(reply.content.decode("utf-8-sig"))))
    assert [r["收盘点位（点）"] for r in rows(response)] == ["3000.00", "", "3300.125"]
    assert all(r["数据版本"] == meta["dataset_identity"] for r in rows(response))
    symbol = meta["securities"][0]["code"]
    stock = api.get(route, params={**query, "kind": "stock", "code": symbol, "end": "2020-01-05"})
    assert stock.status_code == 200 and stock.headers["X-Row-Count"] == "2"
    assert rows(stock)[0]["原始收盘价（元）"] == "1.0000" and rows(stock)[0]["证券代码"] == symbol
    assert rows(stock)[0]["证券名称"] == "'=external name"
    assert not (store.root / "daily-backtests").exists() or not list((store.root / "daily-backtests").iterdir())
    for wrong in ({"dataset": "unregistered"}, {"kind": "arbitrary"}, {"code": "unknown"},
                  {"start": "2020-01-04", "end": "2020-01-05"}):
        assert api.get(route, params={**query, **wrong}).status_code in {400, 409}
    api.cookies.clear()
    assert api.get(route, params=query).status_code == 403
