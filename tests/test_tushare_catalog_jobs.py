import json
from contextlib import nullcontext

import pytest
from fastapi.testclient import TestClient

from lqw import tushare_catalog_jobs as jobs, tushare_pull as pull
from lqw.app import create_app
from lqw.security import Keychain, SessionGuard
from lqw.store import Store
from lqw.worker import _dispatch


def master(code):
    board, exchange = {"SH":("主板","SSE"),"BJ":("北交所","BSE"),"SZ":("主板","SZSE")}[code[-2:]]
    return {"ts_code":code,"symbol":code[:6],"name":code,"exchange":exchange,"market":board,
            "list_status":"L","list_date":"20210101","delist_date":None}


class Provider:
    def __init__(self):
        self.calls=[]
        self.stocks=[master("600001.SH"),master("000001.SZ"),master("920001.BJ")]

    def request(self, api, params, *, fields, limit, offset):
        self.calls.append((api, params, tuple(fields), offset))
        if api=="moneyflow":
            return {"status":"permission_denied","accepted":False}
        if api=="stock_basic":
            rows=[r for r in self.stocks if r["exchange"]==params["exchange"] and r["list_status"]==params["list_status"]]
        elif api=="bse_mapping":
            rows=[]
        elif api=="daily":
            rows=[{"ts_code":r["ts_code"],"trade_date":"20261127","close":"9.365","open":"9.01"} for r in self.stocks
                  if r["ts_code"]==params.get("ts_code",r["ts_code"])]
        else:
            raise AssertionError(api)
        return {"accepted":True,"rows":[{f:r.get(f) for f in fields} for r in rows[offset:offset+limit]],
                "response_sha256":"fixture","at_limit":False}


@pytest.fixture
def service(tmp_path,monkeypatch):
    store=Store(tmp_path/"work",allow_standard_sqlite=True)
    sample=Provider()
    monkeypatch.setattr(pull.precision,"default_end_date",lambda:"2026-11-30")
    monkeypatch.setattr(jobs,"catalog_client",lambda token,entries=None:nullcontext(sample))
    monkeypatch.setattr(pull,"reserve",lambda *a,**k:None)
    monkeypatch.setattr(Keychain,"get",lambda self:"local-test-token")
    monkeypatch.setattr(Keychain,"current_account",lambda self:"slot")
    monkeypatch.setattr(Keychain,"status",lambda self:{"configured":True})
    profile={"account":"slot","credential_id":pull.credential_id(store,"local-test-token"),"checked_at":"one",
             "groups":[],"apis":["daily","stock_basic"],"verified_floor":5000,"limits":pull.rate_policy(5000)}
    store.set_meta(pull.PROFILE,profile)
    guard=SessionGuard("127.0.0.1:8872")
    with TestClient(create_app(store,guard),base_url=guard.origin) as client:
        login=client.post("/api/v1/session",json={"nonce":guard.bootstrap_nonce},headers={"Origin":guard.origin})
        client.headers.update({"Origin":guard.origin,"X-CSRF-Token":login.json()["csrf"]})
        yield store,client,sample


def test_catalog_market_field_selection_and_partial_permission_readback(service):
    store,client,provider=service
    catalog=client.get("/api/v1/tushare-pull/catalog").json()
    equities=next(e for e in catalog["entries"] if e["id"]=="27")
    assert equities["api"]=="daily" and len(equities["outputs"])>8
    scope={"markets":["sh_main","bj"],"start":"2026-11-27","end":"2026-11-27"}
    count=client.post("/api/v1/tushare-pull/roster",json=scope).json()
    assert count["counts"]=={"sh_main":1,"bj":1} and count["total"]==2
    assert client.get("/api/v1/tushare-pull").json()["roster_preview"]==count
    body={**scope,"purpose":"catalog","request_id":"a"*32,
          "selections":[{"id":"170","fields":["ts_code"]},{"id":"27","fields":["ts_code","close"]}]}
    reply=client.post("/api/v1/tushare-pull/start",json=body)
    assert reply.status_code==200, reply.text
    assert client.post("/api/v1/tushare-pull/start",json=body).json()["id"]==reply.json()["id"]
    assert client.post("/api/v1/tushare-pull/start",json={**body,"markets":["bj"]}).status_code==409
    _dispatch(store,store.claim("worker"))
    job=client.get("/api/v1/tushare-pull").json()["job"]
    assert job["status"]=="partial", job
    assert job["completed_groups"]==2 and job["securities"]==2 and job["issues"][0]["api"]=="moneyflow"
    path=pull.directory(store,job["id"])/"raw"
    rows=[row for part in (path/"daily-27").glob("*/*.json") for row in json.loads(part.read_text())["rows"]]
    assert {r["ts_code"] for r in rows}=={"600001.SH","920001.BJ"}
    assert all(list(r)==["ts_code","close"] and r["close"]=="9.365" for r in rows)
    assert json.loads((path/"下载清单.json").read_text())["datasets"][1]["fields"]==["ts_code","close"]


def test_resume_keeps_older_market_scope_separate(service):
    store, client, provider = service
    req = {"markets": ["sz_main"], "start": "2026-11-27", "end": "2026-11-27",
           "selections": [{"id": "363", "fields": ["name"]}]}
    identity = client.post("/api/v1/tushare-pull/start", json=req).json()["id"]
    folder = pull.directory(store, identity)
    plan = pull.read(folder / "plan.json")
    plan["needs_roster"] = plan["selections"][0]["entry"]["market_applies"] = False
    pull.precision._atomic_write_json(folder / "plan.json", plan)
    _dispatch(store, store.claim("worker"))
    job = client.get("/api/v1/tushare-pull").json()["job"]
    assert job["status"] == "blocked" and "新建下载" in job["message"]
    assert not provider.calls and not list((folder / "raw").glob("*"))


def test_catalog_checked_points_and_parameter_errors(service):
    store,client,provider=service
    path="/api/v1/tushare-pull/points"
    result=client.post(path,json={"points":15000,"at_least":True,"checked_at":"one"}).json()
    assert result["reported_points"] is None and result["reported_floor"]==15000 and result["points"] is None
    assert result["verified_floor"]==5000
    body={"markets":["bj"],"start":"2026-11-27","end":"2026-11-27"}
    response=client.post("/api/v1/tushare-pull/start",json={**body,"selections":[{"id":"95","params":{}}]})
    assert response.status_code==409 and "index_daily" in response.text and "ts_code" in response.text
    bad=client.post("/api/v1/tushare-pull/start",json={**body,"selections":[{"id":"27","fields":["fake_column"]}]})
    assert bad.status_code==409 and not provider.calls and store.claim("worker") is None
