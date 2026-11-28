"""Declared native windows preserve decisions and do not truncate long factors."""
from copy import deepcopy
from lqw import v04_service as service
from lqw import v04_execution as execution
from lqw.store import Store
from lqw.v04_inputs import Dataset
from lqw.v04_strategy import history_window_for_strategy, normalize_strategy


def test_native_window_preserves_every_decision_fill_and_account(tmp_path, monkeypatch):
    data = Dataset(service.demo_dataset())
    spec = service.templates()["momentum"]
    study = service.templates()["study_template"] | {"end_date": data.calendar[60]}
    results = []
    for name in ("declared", "legacy"):
        store = Store(tmp_path / name)
        strategy = service.save_strategy(store, spec)
        if name == "legacy":
            monkeypatch.setattr(service, "history_window_for_strategy", lambda value: 80)
        results.append(service.backtest(store, data, strategy["definition"], study, account_id="same"))
    first, second = results
    def economic(value):
        # The exact input manifest changes intentionally, so content-derived
        # plan/order/lot identities differ. All decisions and amounts remain.
        if isinstance(value, dict):
            return {key: economic(item) for key,item in value.items()
                    if key not in {"plan_id", "order_id", "fill_id", "lot_id", "entry_order_id", "event_id", "source_documents"}}
        if isinstance(value, list):
            return [economic(item) for item in value]
        return value
    assert first["economic_account"] == second["economic_account"]
    assert economic(first["metrics"]) == economic(second["metrics"])
    assert first["fills"] and economic(first["fills"]) == economic(second["fills"])
    assert economic([row["evaluation"] for row in first["daily"]]) == economic([row["evaluation"] for row in second["daily"]])


def test_long_momentum_gets_its_anchor_bar_and_python_keeps_full_contract(tmp_path):
    data = Dataset(service.demo_dataset())
    store = Store(tmp_path)
    spec = service.templates()["momentum"]
    spec["entry"]["window"] = 81
    saved = service.save_strategy(store, spec)
    execution.create_account(store, account_id="long", initial_cash="1000000", strategy_family_id=spec["family_id"],
                             execution_config=service.execution_configuration(saved["definition"]))
    prepared = service.prepare_day(store, data, saved["definition"], "long", data.calendar[85])
    assert prepared["evaluation"]["base_hits"]
    assert not prepared["evaluation"]["missing"]
    assert history_window_for_strategy(normalize_strategy(service.templates()["bbi"])) == 80
    python = normalize_strategy(service.templates()["python_strategy"])
    context = data.context(data.calendar[85], history_window=history_window_for_strategy(python))
    assert all(len(rows) == 80 for rows in context["history"].values())
