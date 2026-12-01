from collections import Counter
from contextlib import nullcontext
from datetime import datetime
import json

import pytest
from fastapi.testclient import TestClient

from lqw import tushare_pull as pull
from lqw.app import create_app
from lqw.contracts import ResearchBlocked
from lqw.security import SessionGuard, Keychain
from lqw.store import Store
from lqw.worker import _dispatch


def responses(api, args):
    day = "20240102"
    base = {"ts_code": "600519.SH", "trade_date": day}
    if api == "stock_basic":
        return [{"ts_code": "600519.SH", "symbol": "600519", "name": "样本", "exchange": "SSE",
                 "market": "主板", "list_status": "L", "list_date": "20010827", "delist_date": None}] if args.get("list_status") == "L" else []
    if api == "trade_cal":
        return [{"exchange": "SSE", "is_open": "1", "cal_date": day, "pretrade_date": "20231229"}]
    if api == "daily":
        return [dict(base, open=100, high=101, low=99, close=100, pre_close=99, vol=1000, amount=10000)]
    if api == "adj_factor":
        return [dict(base, adj_factor="1.2345")]
    if api == "index_daily":
        return [{"ts_code": args["ts_code"], "trade_date": day, "close": 2300.5}]
    if api == "daily_basic":
        return [dict(base, total_mv=100000, total_share=100000, float_share=100000)]
    if api == "stk_limit":
        return [dict(base, up_limit=110, down_limit=90)]
    return []


class Provider:
    def __init__(self):
        self.attempts = Counter()
        self.denied = set()

    def request(self, api, args, *, limit, offset=0):
        self.attempts[api] += 1
        if api in self.denied:
            return {"status": "permission_denied", "accepted": False}
        rows = responses(api, args)[offset:offset + limit]
        return {"accepted": True, "rows": rows, "at_limit": False, "response_sha256": "test-original"}


@pytest.fixture
def service(tmp_path, monkeypatch):
    store = Store(tmp_path / "workspace", allow_standard_sqlite=True)
    provider = Provider()
    monkeypatch.setattr(pull, "client_for", lambda _: nullcontext(provider))
    monkeypatch.setattr(pull, "reserve", lambda *args, **kwargs: None)
    monkeypatch.setattr(Keychain, "get", lambda _: "unit-test-credential")
    monkeypatch.setattr(Keychain, "status", lambda _: {"configured": True})
    monkeypatch.setattr(Keychain, "save_verified", lambda self, token: self.store.set_meta(self.reference_key, "test-slot"))
    panel = tmp_path / "active"
    panel.mkdir()
    (panel / "meta.json").write_text(json.dumps({"securities": [{"code": "600519.SH"}]}))
    guard = SessionGuard("127.0.0.1:8321")
    with TestClient(create_app(store, guard, daily_data=panel), base_url=guard.origin) as api:
        result = api.post("/api/v1/session", json={"nonce": guard.bootstrap_nonce}, headers={"Origin": guard.origin})
        api.headers.update({"Origin": guard.origin, "X-CSRF-Token": result.json()["csrf"]})
        yield api, store, provider


def test_full_download_uses_workspace_scope_and_builds_immutable_research_panel(service):
    api, store, provider = service
    checked = api.post("/api/v1/tushare-pull/verify", json={"token": "unit-test-credential"}).json()
    assert checked["profile"]["groups"] == list(pull.GROUPS)
    assert checked["profile"]["points"] is None
    created = api.post("/api/v1/tushare-pull/start", json={
        "groups": list(pull.GROUPS), "start": "2024-01-02", "end": "2024-01-02"})
    assert created.status_code == 200, created.text
    original = pull.directory(store, created.json()["id"])
    task = store.claim("test-worker")
    _dispatch(store, task)
    job = api.get("/api/v1/tushare-pull").json()["job"]
    assert job["status"] == "completed", job
    assert job["done"] == job["total"] and job["completed_groups"] == 8
    assert pull.ready_panels(store)[0]["securities"] == 1
    assert pull.resolve_pull_panel(store, job["id"]) == original / "panel"
    assert pull.read(original / "raw/adj_factor/600519.SH.json")["rows"][0]["adj_factor"] == "1.2345"
    assert pull.read(original / "panel/manifest.json")["start"] == "2024-01-02"
    assert "unit-test-credential" not in json.dumps(checked)
    assert "unit-test-credential" not in json.dumps(store.task(task["id"]))


def test_permissions_and_pause_then_resume_partial_originals(service):
    api, store, provider = service
    provider.denied = set(pull.FIELDS) - {"daily"}
    assert api.post("/api/v1/tushare-pull/verify", json={}).json()["profile"]["groups"] == ["daily"]
    body = {"groups": ["index"], "start": "2024-01-02", "end": "2024-01-02"}
    assert api.post("/api/v1/tushare-pull/start", json=body).status_code == 409
    body["groups"] = ["daily"]
    started = api.post("/api/v1/tushare-pull/start", json=body).json()
    assert api.post("/api/v1/tushare-pull/start", json=body).status_code == 409
    path = "/api/v1/tushare-pull/" + started["id"]
    assert api.post(path + "/pause", json={}).json()["status"] == "paused"
    reopened = Store(store.root, allow_standard_sqlite=True)
    assert pull.effective_job(reopened)["status"] == "paused"
    resumed = api.post(path + "/resume", json={}).json()
    assert resumed["id"] == started["id"]
    task = reopened.claim("test-worker")
    _dispatch(reopened, task)
    assert pull.effective_job(reopened)["status"] == "raw"
    assert not pull.ready_panels(reopened)


def test_unknown_tier_quota_survives_reopen_and_reconfiguration(tmp_path):
    store = Store(tmp_path / "work", allow_standard_sqlite=True)
    today = datetime.now(pull.precision.SHANGHAI_TZ).date().isoformat()
    store.set_meta("tushare_pull_requests", {"date": today, "last": 0, "last_by_api": {}, "calls": {"daily": 8000}})
    with pytest.raises(ResearchBlocked, match="配额"):
        pull.reserve(Store(store.root, allow_standard_sqlite=True), "daily", pull.rate_policy(None))


def test_provider_daily_quota_stops_before_another_attempt(tmp_path):
    import httpx
    store = Store(tmp_path / "work", allow_standard_sqlite=True)
    pull.reserve(store, "daily", pull.rate_policy(None))
    with pull.TushareClient("sample-provider-key", transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"code": 2002, "msg": "抱歉，您每天最多访问该接口8次"})),
        max_attempts=1, field_contract=pull.FIELDS) as client:
        response = client.request("daily", {}, limit=1)
    assert response["rate_hint"] == {"period": "day", "maximum": 8}
    pull.honor_provider_limit(store, "daily", response)
    with pytest.raises(ResearchBlocked, match="限制"):
        pull.reserve(store, "daily", pull.rate_policy(None))
    assert store.meta("tushare_pull_requests")["calls"] == {"daily": 1}


def test_interrupted_page_reuses_saved_rows_and_offset(service, monkeypatch):
    _, store, provider = service
    monkeypatch.setitem(pull.CAPS, "daily", 1)
    job = {"id": "pull-" + "1" * 32, "done": 0}
    batch = {"api": "daily", "group": "daily", "dest": "daily/600519.SH", "params": {"ts_code": "600519.SH"}}
    seen = []
    def first(api, args, *, limit, offset):
        seen.append(offset)
        if offset:
            return {"status": "permission_denied", "accepted": False}
        return {"accepted": True, "rows": [{"close": 100}], "at_limit": True, "response_sha256": "saved"}
    monkeypatch.setattr(provider, "request", first)
    with pytest.raises(ResearchBlocked, match="权限不足"):
        pull.pull_batch(store, job, provider, batch, pull.rate_policy(None), lambda: False, lambda x: None)
    def continuation(api, args, *, limit, offset):
        seen.append(offset)
        return {"accepted": True, "rows": [{"close": 101}], "at_limit": False, "response_sha256": "end"}
    monkeypatch.setattr(provider, "request", continuation)
    pull.pull_batch(store, job, provider, batch, pull.rate_policy(None), lambda: False, lambda x: None)
    assert seen == [0, 1, 1]
    result = pull.read(pull.directory(store, job["id"]) / "raw/daily/600519.SH.json")
    assert result["rows"] == [{"close": 100}, {"close": 101}]


def test_retried_submission_cannot_duplicate_completed_job_and_progress_reads_are_local(service, monkeypatch):
    api, store, provider = service
    api.post("/api/v1/tushare-pull/verify", json={}).raise_for_status()
    body = {"groups": list(pull.GROUPS), "start": "2024-01-02", "end": "2024-01-02", "request_id": "a" * 32}
    first = api.post("/api/v1/tushare-pull/start", json=body).json()
    assert first["id"] == api.post("/api/v1/tushare-pull/start", json=body).json()["id"]
    finish = pull.finish_panel
    checks = []

    def finishing(path, plan):
        job = pull.effective_job(store)
        assert job["done"] == job["total"] and 0 < job["progress"] < 1
        assert 0 < store.task(job["task_id"])["progress"] < 1
        checks.append("building")
        return finish(path, plan)

    monkeypatch.setattr(pull, "finish_panel", finishing)
    _dispatch(store, store.claim("worker"))
    assert checks == ["building"]
    calls = provider.attempts.copy()
    for _ in range(3):
        assert api.get("/api/v1/tushare-pull").json()["job"]["progress"] == 1
    assert api.post("/api/v1/tushare-pull/start", json=body).json()["id"] == first["id"]
    assert api.post("/api/v1/tushare-pull/start", json={**body, "groups": ["daily"]}).status_code == 409
    assert provider.attempts == calls and len(store.tasks()) == 1


def test_crash_after_financial_batch_recovers_copy_without_redownloading_or_claiming_completion(service, monkeypatch):
    api, store, provider = service
    api.post("/api/v1/tushare-pull/verify", json={}).raise_for_status()
    provider.attempts.clear()
    first = api.post("/api/v1/tushare-pull/start", json={
        "groups": ["finance"], "start": "2024-01-02", "end": "2024-01-02"}).json()
    original = pull.pull_batch

    def interrupted(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("simulated process exit after atomic file publication")

    monkeypatch.setattr(pull, "pull_batch", interrupted)
    with pytest.raises(RuntimeError, match="process exit"):
        pull.run_task(store, store.claim("worker"))
    reopened = Store(store.root, allow_standard_sqlite=True)
    reopened.recover()
    for _ in range(3):
        assert api.get("/api/v1/tushare-pull").json()["job"]["status"] == "paused"
    assert provider.attempts == {"balancesheet": 1}
    assert (pull.directory(reopened, first["id"]) / "raw/balancesheet/600519.SH.json").is_file()
    monkeypatch.setattr(pull, "pull_batch", original)
    api.post("/api/v1/tushare-pull/" + first["id"] + "/resume", json={}).raise_for_status()
    _dispatch(reopened, reopened.claim("worker"))
    assert provider.attempts == {"balancesheet": 1, "fina_indicator": 1}
    assert pull.effective_job(reopened)["status"] == "raw"


def test_new_token_cannot_take_over_a_paused_task_same_token_can_resume(service, monkeypatch):
    api, store, provider = service
    vault = {}
    def save(self, token):
        slot = "slot-" + str(len(vault))
        vault[slot] = token
        store.set_meta(self.reference_key, slot)
    monkeypatch.setattr(Keychain, "save_verified", save)
    monkeypatch.setattr(Keychain, "get", lambda self: vault[self.current_account()])
    first_token, second_token = "original-unit-token", "new-unit-token"
    api.post("/api/v1/tushare-pull/verify", json={"token": first_token}).raise_for_status()
    body = {"groups": ["finance"], "start": "2024-01-02", "end": "2024-01-02"}
    row = api.post("/api/v1/tushare-pull/start", json=body).json()
    url = "/api/v1/tushare-pull/" + row["id"]
    api.post(url + "/pause", json={}).raise_for_status()
    api.post("/api/v1/tushare-pull/verify", json={"token": second_token}).raise_for_status()
    calls = provider.attempts.copy()
    rejected = api.post(url + "/resume", json={})
    assert rejected.status_code == 409 and "原 Token" in rejected.text
    assert provider.attempts == calls and store.claim("worker") is None
    api.post("/api/v1/tushare-pull/verify", json={"token": first_token}).raise_for_status()
    api.post(url + "/resume", json={}).raise_for_status()
    _dispatch(store, store.claim("worker"))
    assert pull.effective_job(store)["status"] == "raw"
    assert provider.attempts["balancesheet"] == calls["balancesheet"] + 2
    assert "credential_id" not in api.get("/api/v1/tushare-pull").text


def test_provider_minute_cooldown_survives_restart_and_is_scoped_per_credential(tmp_path, monkeypatch):
    store = Store(tmp_path / "work", allow_standard_sqlite=True)
    wall = [1_720_000_000.0]
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(wall[0], tz)
    monkeypatch.setattr(pull, "datetime", Clock)
    monkeypatch.setattr(pull.time, "time", lambda: wall[0])
    monkeypatch.setattr(pull.time, "sleep", lambda seconds: wall.__setitem__(0, wall[0] + seconds))
    a = {**pull.rate_policy(None), "credential_id": "test-a"}
    b = {**pull.rate_policy(None), "credential_id": "test-b"}
    pull.reserve(store, "daily", a)
    pull.honor_provider_limit(store, "daily", {"rate_hint": {"period": "minute", "maximum": 2}}, a)
    reopened = Store(store.root, allow_standard_sqlite=True)
    initial = wall[0]
    pull.reserve(reopened, "daily", b)
    assert wall[0] == initial
    pull.reserve(reopened, "daily", a)
    assert wall[0] - initial == pytest.approx(60)
    pull.reserve(reopened, "daily", a)
    assert wall[0] - initial == pytest.approx(90)


@pytest.mark.parametrize(("nonempty", "empty", "floor", "rpm", "total", "per_api"), [
    ({"daily", "namechange"}, {"daily_basic", "balancesheet_vip"}, None, 50, 8000, None),
    ({"daily", "daily_basic"}, set(), 2000, 200, None, 100000),
    ({"daily", "balancesheet_vip"}, set(), 5000, 500, None, None),
    ({"daily", "daily_basic", "fina_indicator_vip"}, set(), 5000, 500, None, None),
])
def test_only_populated_points_probes_set_download_tier(service, monkeypatch, nonempty, empty, floor, rpm, total, per_api):
    api, store, provider = service
    observed = []
    def reserve(_, endpoint, policy, stopped=lambda: False):
        observed.append((endpoint, policy["rpm"], policy["daily_total"], policy["daily_per_api"]))
    def answer(endpoint, params, *, limit, offset=0):
        if endpoint in nonempty:
            rows = responses(endpoint, params) or [{"ts_code": "600000.SH", "end_date": "20231231"}]
        elif endpoint in empty:
            rows = []
        else:
            return {"accepted": False, "status": "permission_denied"}
        return {"accepted": True, "rows": rows, "at_limit": False, "response_sha256": "original"}
    monkeypatch.setattr(pull, "reserve", reserve)
    monkeypatch.setattr(provider, "request", answer)
    profile = api.post("/api/v1/tushare-pull/verify", json={}).json()["profile"]
    assert len(observed) == len(pull.FIELDS) and all(check[1:] == (50, 8000, None) for check in observed)
    assert profile["points"] is None and profile["verified_floor"] == floor
    assert profile["limits"] == {"rpm": rpm, "daily_total": total, "daily_per_api": per_api}
    assert api.get("/api/v1/tushare-pull").json()["profile"] == profile
    api.post("/api/v1/tushare-pull/start", json={
        "groups": ["daily"], "start": "2024-01-02", "end": "2024-01-02"
    }).raise_for_status()
    observed.clear()
    _dispatch(store, store.claim("worker"))
    assert pull.effective_job(store)["status"] == "raw"
    assert observed == [("daily", rpm, total, per_api)]


def test_verified_high_tier_obeys_fixed_endpoint_cap_and_actual_provider_downgrade(tmp_path, monkeypatch):
    store = Store(tmp_path / "work", allow_standard_sqlite=True)
    import time
    wall = [time.time()]
    start = wall[0]
    monkeypatch.setattr(pull.time, "time", lambda: wall[0])
    monkeypatch.setattr(pull.time, "sleep", lambda seconds: wall.__setitem__(0, wall[0] + seconds))
    policy = {**pull.rate_policy(5000), "credential_id": "test"}
    for _ in range(2):
        pull.reserve(store, "stock_basic", policy)
    assert wall[0] - start == pytest.approx(60 / 50)
    pull.reserve(store, "daily_basic", policy)
    assert wall[0] - start == pytest.approx(60 / 50 + 60 / 500)
    pull.honor_provider_limit(store, "daily_basic", {"rate_hint": {"period": "minute", "maximum": 2}}, policy)
    pull.reserve(store, "daily_basic", policy)
    after_cooldown = wall[0]
    pull.reserve(store, "daily_basic", policy)
    assert wall[0] - after_cooldown == pytest.approx(60 / 2)
