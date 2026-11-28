"""Company-evidence API, interrupted application, and independent archive edits."""
from copy import deepcopy
import base64
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from lqw import v04_corporate as corporate, v04_corporate_ui as ui
from lqw import v04_execution as execution, v04_service as service
from lqw.migration import MigrationError, export_workspace, import_workspace
from lqw.store import Store, canonical, digest
from test_v04_adversarial import bar, v04_api_client
from test_v04_corporate_actions import action
from test_v04_execution import config, lot, T, E, NEXT
from test_v04_migration import change_document, rewrite_archive


def upload(client, *, raw=b"Explicit original: stock tax basis is zero; shares credited on 2026-10-23.",
           name="notice.txt", fixture_observed_at=NEXT+"T08:00:00+08:00"):
    # Only this synthetic API upload observes the fixture clock. Production
    # source-time checks stay active, and no retained original is redated.
    with patch.object(ui,"utcnow",return_value=fixture_observed_at):
        return client.post("/api/v1/v04/corporate/sources", json={"name":name,
            "content_base64":base64.b64encode(raw).decode(),"description":"实施公告第2页税基与第3页股份到账日"})


def unprocessed(store):
    spec=service.save_strategy(store,service.templates()["momentum"])
    initial_lot=lot(quantity=200)
    initial_lot.update(strategy_version=spec["version"],exit_version=spec["version"])
    execution.create_account(store,account_id="review-account",initial_cash="1000",initial_lots=[initial_lot],
        execution_config=config(),strategy_family_id=spec["definition"]["family_id"],corporate_policy={"tax_profile":"cn_individual_a_share"})
    item=action(stk_div="0.5",stk_co_rate="0.5",div_listdate="20261023",cash_div_tax="0")
    raw={"evidence_kind":"synthetic","calendar":[T,E,NEXT],"securities":[{"security_id":"A","market":"SZSE",
        "board":"main","list_date":"2010-01-01","membership_status":"known"}],
        "bars":[bar("A",day) for day in [T,E,NEXT]],"corporate_actions":[item]}
    data_record=service.save_dataset(store,raw)
    return data_record,item


def prepared(client, store):
    data_record,item=unprocessed(store)
    data=service.load_dataset(store,data_record["id"])
    corporate.process(store,data,"review-account",T,phase="after_close")
    corporate.process(store,data,"review-account",E,phase="before_open")
    blocked=execution.get_account(store,"review-account")
    assert blocked["corporate_blocks"]
    response=upload(client)
    assert response.status_code==200,response.text
    source=response.json()
    request={"dataset_id":data_record["id"],"event_id":item["event_id"],"revision_id":item["revision_id"],
        "source_id":source["id"],"amendments":{"taxable_stock_per_share":"0","bonus_tax_acquisition_date":E},
        "review_ids":list(blocked["corporate_blocks"]),"reason":"逐项核对已保存公告的明确税务及到账条款",
        "effective_date":NEXT,"business_event_id":"review-business-event"}
    return source,request


def make_preview(client,store):
    source,request=prepared(client,store)
    before=execution.get_account(store,"review-account")
    events=corporate.account_events(store,"review-account")
    response=client.post("/api/v1/v04/accounts/review-account/corporate/preview",json=request)
    assert response.status_code==200,response.text
    assert execution.get_account(store,"review-account")==before
    assert corporate.account_events(store,"review-account")==events
    return source,response.json(),before


def test_upload_preserves_real_official_pdf_and_unknown_publication(v04_api_client):
    client,store=v04_api_client
    sha="8063ac7204c79d9f856b7a2e21887aa650bc5e2b2c1bbbecb81ab54473d0939b"
    path=Path(__file__).resolve().parents[1]/"evidence/v04-readiness/corporate-originals"/(sha+".pdf")
    if not path.parent.is_dir():
        pytest.skip("精简交接包未附历史归档 evidence/v04-readiness/corporate-originals")
    raw=path.read_bytes()
    assert hashlib.sha256(raw).hexdigest()==sha
    response=upload(client,raw=raw,name="宁德时代2023年权益分派实施公告.pdf")
    assert response.status_code==200,response.text
    saved=response.json()
    assert saved["sha256"]==sha and (store.root/saved["path"]).read_bytes()==raw
    assert saved["source"]["published_at"] is None and saved["source"]["publication_time_status"]=="unknown"
    assert saved["source"]["availability_evidence"]["available_no_later_than"]==saved["source"]["acquired_at"]


def test_json_credential_upload_is_rejected_without_files_or_records(v04_api_client):
    client,store=v04_api_client
    response=upload(client,raw=b'{"nested":{"api_key":"sentinel-not-a-real-secret"}}',name="unsafe.json")
    assert response.status_code==409,response.text
    assert not store.documents("v04_independent_evidence")
    assert not list((store.root/"v04-evidence").glob("**/*"))


def test_preview_is_read_only_for_account_and_stale_revision_rejects_apply(v04_api_client):
    client,store=v04_api_client
    _,preview,before=make_preview(client,store)
    changed=deepcopy(before["execution_config"]);changed["minimum_commission"]="7"
    execution.configure_account(store,"review-account",changed,business_event_id="unrelated-change",effective_date=NEXT)
    newer=execution.get_account(store,"review-account")
    response=client.post("/api/v1/v04/accounts/review-account/corporate/apply",json={"preview_id":preview["id"]})
    assert response.status_code==409 and response.json()["error"]["code"]=="v04_corporate_preview_stale"
    assert execution.get_account(store,"review-account")==newer
    assert not store.documents("v04_corporate_applied")


def test_upload_observed_after_business_day_still_rejects_preview(v04_api_client):
    client,store=v04_api_client
    _,request=prepared(client,store)
    before=execution.get_account(store,"review-account")
    observed_at="2026-10-27T08:00:00+08:00"
    late=upload(client,fixture_observed_at=observed_at).json()
    assert late["source"]["acquired_at"]==late["source"]["validated_at"]==observed_at
    response=client.post("/api/v1/v04/accounts/review-account/corporate/preview",
        json={**request,"source_id":late["id"]})
    assert response.status_code==409,response.text
    assert response.json()["error"]["code"]=="v04_corporate_review_future_source"
    assert execution.get_account(store,"review-account")==before
    assert not store.documents("v04_corporate_preview")


def test_source_changed_after_preview_cannot_be_applied(v04_api_client):
    client,store=v04_api_client
    source,preview,before=make_preview(client,store)
    path=store.root/source["path"]
    path.chmod(0o600);path.write_bytes(b"different original bytes")
    response=client.post("/api/v1/v04/accounts/review-account/corporate/apply",json={"preview_id":preview["id"]})
    assert response.status_code==409 and response.json()["error"]["code"]=="v04_corporate_source_hash"
    assert execution.get_account(store,"review-account")==before


def test_apply_response_loss_recovers_once_and_source_preview_result_survive_move(v04_api_client,tmp_path):
    client,store=v04_api_client
    source,preview,before=make_preview(client,store)
    original_add=store.add_document
    def interrupted(kind,*args,**kwargs):
        if kind=="v04_corporate_applied":raise RuntimeError("simulated response loss after account commit")
        return original_add(kind,*args,**kwargs)
    with patch.object(store,"add_document",side_effect=interrupted),pytest.raises(RuntimeError):
        ui.apply_preview(store,"review-account",preview["id"])
    committed=execution.get_account(store,"review-account")
    assert committed["revision"]==before["revision"]+1 and not committed["corporate_blocks"]
    response=client.post("/api/v1/v04/accounts/review-account/corporate/apply",json={"preview_id":preview["id"]})
    assert response.status_code==200,response.text
    result=response.json()
    again=client.post("/api/v1/v04/accounts/review-account/corporate/apply",json={"preview_id":preview["id"]})
    assert again.json()==result and execution.get_account(store,"review-account")==committed
    moved=import_workspace(Path(export_workspace(store)["path"]),tmp_path/"restored")
    restored=Store(moved["path"])
    assert execution.get_account(restored,"review-account")==committed
    for record in (source,preview,result):assert restored.get_document(record["id"])==record
    assert (restored.root/source["path"]).read_bytes()==(store.root/source["path"]).read_bytes()


@pytest.mark.parametrize("change",["path","bytes"])
def test_rehashed_archive_cannot_disconnect_source_metadata_from_sealed_file(v04_api_client,tmp_path,change):
    client,store=v04_api_client
    source=upload(client).json()
    archive=Path(export_workspace(store)["path"])
    def edit(db,members):
        change_document(db,source["id"],lambda value:value.update(**{change:value[change]+(".missing" if change=="path" else 1)}))
    poisoned=rewrite_archive(archive,tmp_path/(change+"-poisoned.zip"),edit)
    with pytest.raises(MigrationError):import_workspace(poisoned,tmp_path/(change+"-destinations"))


def test_registration_saved_before_account_commit_survives_move_and_resumes_once(tmp_path):
    store=Store(tmp_path/"source")
    data_record,item=unprocessed(store)
    data=service.load_dataset(store,data_record["id"])
    original_stage=corporate._stage
    def crash_before_register(*args,**kwargs):
        if args[4]=="register":raise RuntimeError("crash after registration document")
        return original_stage(*args,**kwargs)
    with patch.object(corporate,"_stage",side_effect=crash_before_register),pytest.raises(RuntimeError):
        corporate.process(store,data,"review-account",T,phase="after_close")
    saved=store.documents("v04_entitlement_registration")
    assert len(saved)==1 and not execution.get_account(store,"review-account")["corporate_rights"]
    moved=import_workspace(Path(export_workspace(store)["path"]),tmp_path/"restored")
    restored=Store(moved["path"])
    corporate.process(restored,service.load_dataset(restored,data_record["id"]),"review-account",T,phase="after_close")
    before=execution.get_account(restored,"review-account")
    corporate.process(restored,service.load_dataset(restored,data_record["id"]),"review-account",T,phase="after_close")
    assert execution.get_account(restored,"review-account")==before
    assert restored.documents("v04_entitlement_registration")==saved
    assert before["corporate_rights"][item["event_id"]]["registration"]["quantity"]==200


def test_later_same_day_account_event_cannot_change_registration_evidence(tmp_path):
    store=Store(tmp_path/"source")
    data_record,_=unprocessed(store)
    data=service.load_dataset(store,data_record["id"])
    corporate.process(store,data,"review-account",T,phase="after_close")
    registrations=store.documents("v04_entitlement_registration")
    account=execution.get_account(store,"review-account")
    changed=deepcopy(account["execution_config"]);changed["minimum_commission"]="7"
    execution.configure_account(store,"review-account",changed,business_event_id="same-day-config",effective_date=T)
    moved=import_workspace(Path(export_workspace(store)["path"]),tmp_path/"restored")
    assert Store(moved["path"]).documents("v04_entitlement_registration")==registrations


@pytest.mark.parametrize("change",["dataset","source_timing"])
def test_rehashed_preview_preserves_dataset_and_uploaded_source_chain(v04_api_client,tmp_path,change):
    client,store=v04_api_client
    source,preview,_=make_preview(client,store)
    different=deepcopy(service.load_dataset(store,preview["dataset_id"]).data)
    different["corporate_actions"]=[]
    unrelated=service.save_dataset(store,different)
    archive=Path(export_workspace(store)["path"])
    def edit(db,members):
        value=json.loads(db.execute("SELECT payload FROM documents WHERE id=?",(preview["id"],)).fetchone()[0])
        if change=="dataset":
            value["dataset_id"]=unrelated["id"]
        else:
            for item in value["request"]["action"]["sources"]:
                if item["id"]==source["source"]["id"]:
                    item.update(published_at=T+"T08:00:00+08:00",publication_time_status="user_declared")
            value["event"]["action"]=deepcopy(value["request"]["action"])
        raw=canonical(value)
        db.execute("UPDATE documents SET id=?,payload=?,payload_sha256=? WHERE id=?",
            ("v04-corporate-preview-"+digest(value),raw,hashlib.sha256(raw.encode()).hexdigest(),preview["id"]))
    poisoned=rewrite_archive(archive,tmp_path/"preview-wrong-dataset.zip",edit)
    with pytest.raises(MigrationError):import_workspace(poisoned,tmp_path/"preview-wrong-dataset-destination")
