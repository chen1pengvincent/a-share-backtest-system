"""The stock list, quotes and evidence must all refer to exactly one signal day."""
from decimal import Decimal

import numpy as np
from fastapi.testclient import TestClient

from lqw import v04_service
from lqw.app import create_app
from lqw.research_assets import save_version
from lqw.security import SessionGuard
from lqw.store import Store
from test_data_integrity import make_fixture, spec_fixture


BASE = "/api/v1/daily-strategy-picks"


def connected(client, guard):
    client.post("/api/v1/session", json={"nonce": guard.bootstrap_nonce},
                headers={"Origin": guard.origin}).raise_for_status()


def test_daily_scan_uses_saved_factor_and_strictly_binds_prices(tmp_path):
    root = tmp_path / "panel"
    make_fixture(root)
    store = Store(tmp_path / "ws", allow_standard_sqlite=True)
    factor = save_version(store, {"asset_type": "factor", "definition": {
        "name": "两日动量", "kind": "momentum", "window": 2, "price_basis": "raw"}})
    spec = spec_fixture()
    spec["entry"]["threshold"] = "-1"
    spec["factor_layers"] = [{"factor": factor["definition"], "uses": ["rank"], "direction": "ascending"}]
    version = save_version(store, {"asset_type": "strategy", "definition": spec,
                                   "factor_refs": [{"index": 0, "factor_id": factor["id"]}]})
    guard = SessionGuard("127.0.0.1:8977")
    with TestClient(create_app(store, guard, daily_data=root), base_url=guard.origin) as client:
        assert client.get(BASE + "/options").status_code == 403
        connected(client, guard)
        menu = client.get(BASE + "/options").json()
        assert version["id"] in [s["id"] for s in menu["strategies"]]
        params = {"dataset_id": menu["dataset_id"], "strategy_id": version["id"], "date": "2020-01-03"}
        selected = client.get(BASE + "/scan", params=params).json()
        assert (selected["mode"], selected["strategy_version"]) == ("scan", version["version"])
        assert [row["security_id"] for row in selected["picks"]] == ["S1", "S2"]
        for rank, row in enumerate(selected["picks"], 1):
            assert (row["rank"], row["close"], row["change"]) == (rank, 1, 0)
            assert row["anchors"]["signal_date"] == params["date"]
            layer = row["layers"][0]
            assert (layer["name"], layer["version"], layer["uses"]) == (factor["name"], factor["version"], ["rank"])
            assert Decimal(layer["factor"]["value"]) == 0
        chart_params = {"dataset_id": menu["dataset_id"], "date": params["date"], "basis": "forward",
                        "security_id": "S1", "fingerprint": selected["fingerprint"]}
        chart = client.get(BASE + "/chart", params=chart_params).json()
        assert [r["date"] for r in chart["rows"]] == menu["calendar"][:3]
        assert chart["anchor"]["date"] == params["date"]
        assert Decimal(chart["rows"][-1]["raw_close"]) == selected["picks"][0]["close"]
        assert Decimal(chart["rows"][-1]["volume"]) == 10 and chart["rows"][-1]["amount"] is None
        first = client.get(BASE + "/scan", params={**params, "date": menu["calendar"][0]}).json()
        assert first["picks"] == []
        assert [r["indicators"]["status"] for r in first["excluded"]] == ["warmup", "warmup"]
        assert client.get(BASE + "/scan", params={**params, "date": "2020-01-05"}).status_code == 409
        # Adversarially replace only FUTURE observations; selection at T must be unchanged,
        # while the former chart request must reject the changed file fingerprint.
        with np.load(root / "bars.npz", allow_pickle=False) as source:
            arrays = {k: source[k] for k in source.files}
        later = arrays["date"] > 2
        for key in ("close", "open", "low", "high", "adj_factor"):
            arrays[key][later] *= 7
        np.savez(root / "bars.npz", **arrays)
        assert client.get(BASE + "/chart", params=chart_params).status_code == 409
        repeated = client.get(BASE + "/scan", params=params).json()
        assert repeated["fingerprint"] != selected["fingerprint"]
        assert repeated["picks"] == selected["picks"]
        same_day = client.get(BASE + "/chart", params={**chart_params, "fingerprint": repeated["fingerprint"]}).json()
        assert same_day == chart
        assert not any(store.documents(k) for k in ("v04_daily", "v04_schedule", "v04_account_binding", "v04_plan", "research_run"))
        assert not store.tasks()


def test_saved_candidate_uses_original_record_and_dataset_even_with_newer_market(tmp_path):
    store = Store(tmp_path / "ws", allow_standard_sqlite=True)
    raw_market = v04_service.demo_dataset()
    market = v04_service.save_dataset(store, raw_market)
    strategy = v04_service.save_strategy(store, spec_fixture())
    day = raw_market["calendar"][21]
    candidate = {"security_id": "DEMO_01", "reason": "原次判断中的依据", "target_weight": "0.17"}
    record = store.add_document("v04_daily", {"date": day, "account_id": "A", "dataset_id": market["id"],
        "strategy_id": strategy["id"], "evaluation": {"candidates": [candidate], "strategy_version": strategy["version"]},
        "publication": {"status": "effective"}}, "frozen-day")
    # Register a different OHLC file for the same securities and dates.
    for row in raw_market["bars"]:
        for field in ("open", "high", "low", "close"):
            row[field] = str(Decimal(row[field]) * 3)
    v04_service.save_dataset(store, raw_market)
    guard = SessionGuard("127.0.0.1:8978")
    with TestClient(create_app(store, guard, daily_data=tmp_path / "absent"), base_url=guard.origin) as client:
        connected(client, guard)
        assert client.get(BASE + "/options").json()["records"][0]["id"] == record["id"]
        prefix = BASE + "/records/frozen-day"
        selection = client.get(prefix).json()
        assert selection["mode"] == "saved" and selection["asset"]["id"] == strategy["id"]
        assert selection["dataset_id"] == market["id"] and selection["account_id"] == "A"
        assert len(selection["picks"]) == 1 and not selection["excluded"]
        assert candidate.items() <= selection["picks"][0].items()
        chart = client.get(prefix + "/chart", params={"security_id": "DEMO_01", "basis": "forward"}).json()
        assert chart["dataset_id"] == market["id"] and chart["anchor"]["date"] == day
        assert max(row["date"] for row in chart["rows"]) == day
        assert float(chart["rows"][-1]["raw_close"]) == selection["picks"][0]["close"]
        assert store.get_document(record["id"]) == record
        missing_record = store.add_document("v04_daily", {"account_id":"A", "date":day, "dataset_id":"missing",
            "strategy_id":"missing", "evaluation":{"candidates":[candidate], "strategy_version":"V"}}, "old-day")
        original = client.get(BASE + "/records/" + missing_record["id"]).json()
        assert original["picks"][0]["close"] is None and original["picks"][0]["reason"] == candidate["reason"]
        assert original["source_warning"] and original["asset"]["version"] == "V"
