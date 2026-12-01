"""Asset versions keep calculation snapshots and survive an independent workspace restore."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lqw.app import create_app
from lqw.contracts import ResearchBlocked
from lqw.migration import export_workspace, import_workspace
from lqw.research_assets import list_assets, read_draft, resolve_asset, save_draft, save_version
from lqw.security import SessionGuard
from lqw.store import Store
from lqw.v04_service import save_strategy_draft
from lqw.v04_strategy import normalize_factor, normalize_strategy, test_strategy as strategy_template


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "workspace", allow_standard_sqlite=True)


def factor(window=5):
    return {"name": "动量", "kind": "momentum", "window": window, "price_basis": "raw"}


def save_factor(store, window=5, family="factor-family", parent=None):
    return save_version(store, {"asset_type":"factor","family_id":family,"parent_id":parent,"definition":factor(window)})


def test_cross_strategy_versions_and_absence_of_daily_side_effects(store):
    saved = save_factor(store)
    assert saved["definition"] == normalize_factor(factor())
    assert saved == save_factor(store)
    twin = save_factor(store, family="a-different-object")
    assert twin["id"] != saved["id"] and twin["version"] == saved["version"]
    for use in ["rank","filter"]:
        spec = strategy_template()
        spec["name"] = "策略" + use
        layer = {"factor":saved["definition"],"uses":[use]}
        layer.update({"direction":"descending"} if use=="rank" else {"filter":{"operator":">","threshold":"0"}})
        spec["factor_layers"] = [layer]
        refs = [{"index":0,"factor_id":saved["id"]}]
        owned = save_version(store, {"asset_type":"strategy","family_id":use,"definition":spec,"factor_refs":refs})
        assert resolve_asset(store, owned["engine_id"])["definition"] == normalize_strategy(spec)
        assert owned["definition"] == normalize_strategy(spec)
        assert owned["factor_refs"] == refs
    old = owned
    newer = save_factor(store, 20, parent=saved["id"])
    new_definition = deepcopy(old["definition"])
    new_definition["factor_layers"][0]["factor"] = newer["definition"]
    with pytest.raises(ResearchBlocked, match="选定版本"):
        save_version(store, {"asset_type":"strategy","family_id":"filter","definition":new_definition,"factor_refs":refs})
    new = save_version(store, {"asset_type":"strategy","parent_id":old["id"],"definition":new_definition,
                              "factor_refs":[{"index":0,"factor_id":newer["id"]}]})
    assert new["id"] != old["id"] and new["parent_id"] == old["id"]
    assert resolve_asset(store, old["id"])["definition"]["factor_layers"][0]["factor"]["window"] == 5
    assert store.meta("settings")["schedule_enabled"] is False
    for kind in ["v04_account_event","v04_activation","v04_plan"]:
        assert not store.documents(kind)
    assert not store.tasks()


def test_raw_draft_conflict_preserves_both_and_workspace_restores_graph(store, tmp_path):
    original = {"draft_id":"draft-test","revision":0,"asset_type":"factor","name":"草稿","family_id":"factor-family",
                "editor":{"mode":"json","text":'{"name":'}}
    draft = save_draft(store, original)
    assert draft["revision"] == 1
    assert save_draft(store, original)["revision"] == 1
    def edit(text):
        return save_draft(store, {**original,"revision":1,"editor":{"text":text}})
    with ThreadPoolExecutor(2) as pool:
        documents = list(pool.map(edit, ["{未完成A","{未完成B"]))
    assert len({d["id"] for d in documents})==2
    assert sorted(read_draft(store, d["id"])["editor"]["text"] for d in documents)==["{未完成A","{未完成B"]
    saved = save_factor(store)
    template = strategy_template()
    strategy = save_version(store, {"asset_type":"strategy","family_id":"test-strategy","definition":template})
    macro = save_version(store, {"asset_type":"macro-period","family_id":"month",
                                "definition":{"name":"观察时段","start":"2025-03-03","end":"2025-03-10"}})
    definition = {"name":"三月观察","macro_id":macro["id"],"strategy_id":strategy["id"],"factor_id":saved["id"],
                  "layer":{"uses":["filter"],"filter":{"operator":">","threshold":"0.2"}}}
    combo = save_version(store, {"asset_type":"combo","family_id":"combo","definition":definition})
    assert resolve_asset(store, combo["id"])["definition"]==definition
    bundle = export_workspace(store)
    restored = import_workspace(Path(bundle["path"]), tmp_path/"restored")
    copied = Store(restored["path"], allow_standard_sqlite=True)
    assert resolve_asset(copied, combo["id"])["definition"]==definition
    assert resolve_asset(copied, saved["id"])["definition"]==saved["definition"]
    assert read_draft(copied, draft["id"])["editor"]==read_draft(store, draft["id"])["editor"]


def test_routes_and_old_versions_need_no_data(store):
    old = save_strategy_draft(store, {"name":"旧草稿"}, "待补规则")
    guard = SessionGuard("127.0.0.1:8765")
    app = create_app(store, guard)
    with TestClient(app, base_url=guard.origin) as client:
        assert client.get("/api/v1/research-assets").status_code==403
        bootstrap = client.post("/api/v1/session", headers={"Origin":guard.origin},json={"nonce":guard.bootstrap_nonce})
        client.headers.update({"Origin":guard.origin,"X-CSRF-Token":bootstrap.json()["csrf"]})
        data = client.get("/api/v1/research-assets").json()
        assert data["drafts"][0]["id"]==old["id"] and "editor" not in data["drafts"][0]
        assert client.get("/api/v1/research-assets/templates").json()["strategies"]["ma"]["kind"]=="price_above_ma"
        response = client.post("/api/v1/research-assets/versions", json={"asset_type":"factor","family_id":"test","definition":factor()})
        assert response.status_code==200
        value = response.json()
        assert client.get("/api/v1/research-assets/versions/"+value["id"]).json()==value


def test_three_generations_of_old_snapshot_strategies_share_history(store):
    root = store.add_document("strategy", {"name":"旧规则", "spec":{"strategy":{"kind":"buy_hold"}}})
    middle = store.add_document("strategy", {"name":"第二版", "spec":{"strategy":{"kind":"buy_hold"}}, "parent_id":root["id"]})
    leaf = store.add_document("strategy", {"name":"第三版", "spec":{"strategy":{"kind":"buy_hold"}}, "parent_id":middle["id"]})
    versions = list_assets(store)["versions"]
    assert {v["id"] for v in versions} == {root["id"], middle["id"], leaf["id"]}
    assert len({v["family_id"] for v in versions}) == 1
    assert all(v["source"] == "legacy" for v in versions)


def test_failed_asset_attachment_keeps_engine_and_library_consistent(store, monkeypatch):
    original = store.add_document
    def fail_second(kind, *args, **kwargs):
        if kind == "research_asset_version":
            raise RuntimeError("写入失败")
        return original(kind, *args, **kwargs)
    monkeypatch.setattr(store, "add_document", fail_second)
    body = {"asset_type":"strategy","family_id":"one","definition":strategy_template()}
    with pytest.raises(RuntimeError, match="写入失败"):
        save_version(store, body)
    assert not store.documents("v04_strategy")
    monkeypatch.setattr(store, "add_document", original)
    saved = save_version(store, body)
    assert resolve_asset(store, saved["engine_id"])["definition"] == saved["definition"]
