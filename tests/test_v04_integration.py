from copy import deepcopy
from decimal import Decimal
import pytest
from lqw.store import Store
from lqw.v04_inputs import Dataset
from lqw import v04_service as service, v04_execution as execution
from lqw.v04_corporate import process
from lqw.contracts import ResearchBlocked


def small_data():
    value=service.demo_dataset()
    value["calendar"]=value["calendar"][:30]
    value["bars"]=[r for r in value["bars"] if r["date"] in value["calendar"]]
    return value


def test_cash_event_registration_entitlement_payment_separate_and_idempotent(tmp_path):
    store=Store(tmp_path);data=small_data();days=data["calendar"];sid="DEMO_01"
    data["cash_distributions"]=[{"event_id":"cash","security_id":sid,"record_date":days[0],"entitlement_date":days[1],
        "payment_date":days[2],"cash_per_share":"0.362","payment_phase":"after_close","source_refs":["manual-original"],"payment_source":"test-receipt"}]
    data=Dataset(data)
    lot={"lot_id":"original","security_id":sid,"quantity":100,"buy_date":"2025-12-01","sellable_date":"2025-12-02",
         "fill_price":"10","cost":"1000","strategy_version":"v1","exit_version":"v1","anchors":{}}
    execution.create_account(store,account_id="a",initial_cash="5000",initial_lots=[lot],strategy_family_id="family",
        execution_config=service.execution_configuration(service.test_strategy()))
    process(store,data,"a",days[0],phase="after_close")
    process(store,data,"a",days[1],phase="before_open")
    account=execution.get_account(store,"a")
    assert account["cash"]=="5000.00"
    assert account["receivables"]["cash:entitlement"]["remaining_amount"]=="36.20"
    process(store,data,"a",days[1],phase="after_close")
    process(store,data,"a",days[2],phase="after_close")
    final=execution.get_account(store,"a")
    assert final["cash"]=="5036.20" and final["receivables"]["cash:entitlement"]["remaining_amount"]=="0.00"
    process(store,data,"a",days[2],phase="after_close")
    assert execution.get_account(store,"a")==final
    assert execution.replay_account(store,"a")["account"]==final


def test_batch_daily_chart_and_display_only_same_economics(tmp_path):
    store=Store(tmp_path);raw=small_data();data=service.save_dataset(store,raw);dataset=Dataset(raw)
    spec=service.save_strategy(store,service.test_strategy())
    study=service.templates()["study_template"]|{"start_date":raw["calendar"][21],"end_date":raw["calendar"][26],"label":{"definition":"next_open_raw_close","horizon":1,"as_of":raw["calendar"][-1]}}
    batch=service.backtest(store,dataset,spec["definition"],study,account_id="batch",initial_cash="10000")
    service.create_strategy_account(store,spec["id"],"incremental","10000")
    days=[d for d in raw["calendar"] if study["start_date"]<=d<=study["end_date"]]
    for i,day in enumerate(days):
        if i:service.execute_day(store,dataset,"incremental",day,event_id="open:"+day)
        if i<len(days)-1:service.daily(store,{"account_id":"incremental","dataset_id":data["id"],"date":day})
    a=execution.get_account(store,"incremental")
    assert a["cash"]==batch["account"]["cash"]
    assert [(r["security_id"],r["quantity"],r["cost"]) for r in a["lots"]]==[(r["security_id"],r["quantity"],r["cost"]) for r in batch["account"]["lots"]]
    shown=deepcopy(spec["definition"])
    shown["factor_layers"]=[{"factor":{"name":"price","kind":"field","field":"close","window":1,"price_basis":"raw"},"uses":["display"]}]
    display=service.backtest(store,dataset,shown,study,account_id="shown",initial_cash="10000")
    assert display["metrics"]["net_return"]==batch["metrics"]["net_return"]
    assert [(r["date"],r["side"],r["security_id"],r["quantity"]) for r in display["fills"]]==[(r["date"],r["side"],r["security_id"],r["quantity"]) for r in batch["fills"]]
    assert display["strategy_factor_diagnostics"]
    store.add_document("v04_run",{"type":"backtest","dataset_id":data["id"],"result":batch},"chart-run")
    original=service.chart_data(store,"chart-run","DEMO_01")
    adjusted=service.chart_data(store,"chart-run","DEMO_01","forward")
    assert original["rows"][-1]["close"]==adjusted["rows"][-1]["close"]
    assert len(original["rows"])==30
    assert adjusted["anchor"]["date"]==raw["calendar"][-1]


def test_live_activation_requires_both_sample_and_backtest(tmp_path):
    store=Store(tmp_path);spec=service.save_strategy(store,service.test_strategy())
    store.add_document("v04_run",{"strategy_id":spec["id"],"type":"backtest","result":{"status":"completed"}})
    with pytest.raises(ResearchBlocked,match="样例"):
        service.create_strategy_account(store,spec["id"],"live","10000",mode="live")
    assert not store.documents("v04_account_binding")


def test_offline_replay_uses_saved_bytes_and_new_account_without_provider(tmp_path, monkeypatch):
    from lqw.data import TushareClient
    store=Store(tmp_path);raw=small_data();data=service.save_dataset(store,raw)
    spec=service.save_strategy(store,service.test_strategy())
    study=service.templates()["study_template"]|{"start_date":raw["calendar"][21],"end_date":raw["calendar"][26],
        "split":{"train_end":raw["calendar"][23],"validation_start":raw["calendar"][24]},
        "label":{"definition":"next_open_raw_close","horizon":1,"as_of":raw["calendar"][-1]}}
    def forbidden(*args,**kwargs):
        raise AssertionError("离线研究不得调用供应商")
    monkeypatch.setattr(TushareClient,"request",forbidden)
    task=store.enqueue("v04_research",{"type":"backtest","dataset_id":data["id"],"strategy_id":spec["id"],"study":study,"initial_cash":"10000"})
    store.update_task(task["id"],status="running")
    service.research_task(store,task)
    original=store.get_document("v04-run-"+task["id"])
    replay=service.replay_run(store,original["id"])
    store.update_task(replay["id"],status="running")
    service.research_task(store,replay)
    result=store.get_document("v04-run-"+replay["id"])
    assert result["replay_of"]==original["id"]
    assert all(result["replay_comparison"]["sections_equal"].values())
    assert result["replay_comparison"]["same_source_code"] is True
    assert result["result"]["account_id"]!=original["result"]["account_id"]
    segments=result["result"]["time_validation"]
    assert segments[1]["beginning_equity"]==segments[0]["ending_equity"]
    assert segments[1]["parameters_refit"] is False
    assert store.get_document(original["id"])["result"]==original["result"]


def test_time_split_diagnostics_purges_actual_label_overlap():
    from lqw.v04_research import time_split_diagnostics
    rows=[{"date":day,"security_id":str(sid),"factor_status":"known","factor_value":str(sid),
        "label_status":"mature","label_value":str(sid/100),"label_start":day,"label_end":end}
        for day,end in (("2026-01-05","2026-01-06"),("2026-01-06","2026-01-08"),("2026-01-08","2026-01-09")) for sid in range(1,5)]
    result=time_split_diagnostics(rows,{"split":{"train_end":"2026-01-06","validation_start":"2026-01-08"},"groups":2})
    assert len(result["training"])==len(result["purged_overlap"])==len(result["validation"])==4
    assert result["training_diagnostics"]["mean_rank_ic"]==1
    assert result["validation_diagnostics"]["mean_rank_ic"]==1
