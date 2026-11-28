"""The shared read-only window must preserve complete business preparation."""
from copy import deepcopy

from lqw import v04_service as service, v04_execution as execution
from lqw.store import Store,canonical
from lqw.v04_inputs import Dataset
from lqw.v04_partitioned import write_partitioned,open_registered_partitioned


def test_readonly_partition_preserves_plans_and_does_not_leak_frozen_values(tmp_path):
    raw=service.demo_dataset()
    memory=Dataset(raw)
    path=tmp_path/"input.sqlite"
    saved=write_partitioned(path,raw,iter(memory.data["bars"]))
    reader=open_registered_partitioned(path,expected_sha256=saved["file_sha256"],
        expected_identity=saved["identity"],validation_proof=saved["validation_proof"])
    assert reader._static_eligible
    store=Store(tmp_path/"workspace")
    strategy=service.save_strategy(store,service.test_strategy("momentum"))
    version=strategy["definition"]["version"]
    lot={"lot_id":"held","security_id":"DEMO_01","quantity":100,"buy_date":"2025-12-01","sellable_date":"2025-12-02",
         "fill_price":"10","cost":"1000","strategy_version":version,"exit_version":version,"anchors":{}}
    execution.create_account(store,account_id="same-account",initial_cash="10000",initial_lots=[lot],
        execution_config=service.execution_configuration(strategy["definition"]),strategy_family_id=strategy["definition"]["family_id"])
    for day in memory.calendar[21:24]:
        expected=service.prepare_day(store,memory,strategy["definition"],"same-account",day)
        actual=service.prepare_day(store,reader,strategy["definition"],"same-account",day)
        assert actual==expected
        assert canonical(actual)==canonical(expected)
        # Editing a produced order never edits the cached historical rule.
        copied=deepcopy(actual)
        if copied["draft"]["orders"]:
            copied["draft"]["orders"][0]["quantity"]=999999
            assert service.prepare_day(store,reader,strategy["definition"],"same-account",day)==expected
    assert reader.statistics.get("rolling_advances",0)>0
    reader.close()
