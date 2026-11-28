"""Offline readiness preparation must preserve observations and bounded scope."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import canonical, digest
from lqw.v04_ingestion import _contract, normalize_config
from lqw.v04_inputs import Dataset, timestamp
from scripts import v04_readiness_prepare_daily as prepare


# Explicit simulated validation time for this fixed 26-30 October fixture;
# neither the system clock nor the retained originals' observation times change.
PREPARATION_CHECKED_AT="2026-10-26T08:00:00+08:00"


@pytest.fixture(scope="module")
def retained_source(tmp_path_factory):
    original=Path(os.environ.get("LQW_READINESS_TEST_SOURCE", "/tmp/lqw-v04-ui-smoke-20261023"))
    if not (original/"workspace.sqlite3").is_file():
        if "LQW_READINESS_TEST_SOURCE" in os.environ:
            pytest.fail("The explicitly selected retained readiness test source is unavailable")
        pytest.skip("The explicitly retained real 2026-10-23 acceptance source is unavailable")
    root=tmp_path_factory.mktemp("retained-real-source")
    source=sqlite3.connect((original/"workspace.sqlite3").as_uri()+"?mode=ro",uri=True)
    target=sqlite3.connect(root/"workspace.sqlite3")
    target.execute("CREATE TABLE documents(id TEXT PRIMARY KEY,kind TEXT,payload TEXT,payload_sha256 TEXT)")
    def copy_document(identity):
        row=source.execute("SELECT id,kind,payload,payload_sha256 FROM documents WHERE id=?",(identity,)).fetchone()
        assert row is not None
        target.execute("INSERT OR IGNORE INTO documents VALUES(?,?,?,?)",row)
        return json.loads(row[2])
    def copy_file(relative):
        destination=root/relative;destination.parent.mkdir(parents=True,exist_ok=True)
        destination.write_bytes((original/relative).read_bytes())
    saved=copy_document(prepare.SEED_ID);copy_file(saved["data_file"])
    seed=json.loads((root/saved["data_file"]).read_bytes())
    for item in seed["source_manifest"]:
        receipt=copy_document(item["receipt_id"])
        copy_document(receipt["attempt_id"]);copy_file(receipt["raw_path"])
    session=copy_document(seed["update_session_id"]);copy_document(session["config_id"])
    target.commit();target.close();source.close()
    return root


def fingerprint(root):
    return {str(path.relative_to(root)):hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


def test_real_bundle_is_read_only_and_contract_does_not_grant_past_eligibility(retained_source,tmp_path):
    before=fingerprint(retained_source)
    output=tmp_path/"prepared"
    summary=prepare.prepare_daily(output,retained_source,checked_at=PREPARATION_CHECKED_AT)
    assert fingerprint(retained_source)==before
    assert summary["historical_bar_count"]==80 and summary["full_company_dividend_rows"]==98
    assert summary["current_tax_original_count"]==4 and summary["network_requests"]==0
    assert summary["prepared_at"]==PREPARATION_CHECKED_AT
    assert not any(summary[key] for key in ("workspace_modified","account_created","configuration_saved","schedule_enabled","background_installed","whole_market_claimed"))
    files={str(p.relative_to(output)):p.read_bytes() for p in output.rglob("*") if p.is_file()}
    old=json.loads(files["prior/seed-dataset.json"]);seed=json.loads(files["seed.json"])
    assert seed["bars"]==old["bars"] and "update_session_id" not in seed
    assert seed["preparation_evidence"]["parent_update_session_id"]==old["update_session_id"]
    assert seed["preparation_evidence"]["historical_formal_signal_eligibility_granted"] is False
    data=Dataset(seed);at=timestamp("2026-10-26T20:30:00+08:00")
    accepted=_contract(data,prepare.SID,"2026-10-26","2026-10-27",at)
    assert accepted["price_limits"]["up_ratio"]=="0.10"
    assert _contract(data,prepare.SID,"2026-10-26","2026-10-27",timestamp("2026-10-26T07:59:59+08:00")) is None
    assert _contract(data,prepare.SID,"2026-10-23","2026-10-26",at) is None
    assert _contract(data,prepare.SID,"2026-10-30","2026-11-02",at) is None
    assert accepted["corporate_coverage"]["required_announcement_scan"]["date_fields"]==["ann_date","imp_ann_date"]
    config=normalize_config(json.loads(files["update-config-template.json"]))
    assert config["seed_dataset_id"]==summary["seed_dataset_id"] and config["max_requests"]==40
    manifest=json.loads(files["manifest.json"])
    assert len(manifest["files"])==len(files)-1
    for entry in manifest["files"]:
        assert len(files[entry["path"]])==entry["bytes"]
        assert hashlib.sha256(files[entry["path"]]).hexdigest()==entry["sha256"]
    originals=json.loads(files["original-index.json"])
    for entry in originals:
        assert hashlib.sha256(files[entry["path"]]).hexdigest()==entry["sha256"]
        if entry["kind"]=="official_dividend_tax_rule":
            assert entry["published_at"] is None and entry["historical_capture"] is False
    rule_proof=json.loads(files["selected-rule-evidence.json"])
    assert "v04-rule-catalog-"+digest(rule_proof["catalog_identity_input"])==rule_proof["catalog_id"]
    selected=deepcopy(rule_proof["selected_entry"])
    identity=selected.pop("id");selected["rule"].pop("identity")
    assert "v04-rule-"+digest(selected)==identity==accepted["rule_evidence"]["entry_id"]
    for source in rule_proof["selected_sources"].values():
        assert hashlib.sha256(files[source["path"]]).hexdigest()==source["sha256"]


def test_original_bytes_change_blocks_before_any_output(retained_source,tmp_path):
    clone=tmp_path/"source";shutil.copytree(retained_source,clone)
    raw=next(clone.glob("v04-originals/**/*.bin"));raw.write_bytes(raw.read_bytes()+b" ")
    output=tmp_path/"prepared"
    with pytest.raises(ValueError,match="摘要不符"):
        prepare.prepare_daily(output,clone,checked_at=PREPARATION_CHECKED_AT)
    assert not output.exists()


def test_rehashed_receipt_cannot_override_original_observation(retained_source,tmp_path):
    clone=tmp_path/"source";shutil.copytree(retained_source,clone)
    db=sqlite3.connect(clone/"workspace.sqlite3")
    rows=db.execute("SELECT id,payload FROM documents WHERE kind='v04_update_receipt'").fetchall()
    identity,payload=next((identity,json.loads(payload)) for identity,payload in rows if json.loads(payload)["request"]["api"]=="daily")
    payload["rows"][0]["close"]=9999
    encoded=canonical(payload)
    db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?",(encoded,hashlib.sha256(encoded.encode()).hexdigest(),identity))
    db.commit();db.close()
    with pytest.raises(ValueError,match="response_mismatch"):
        prepare.build_bundle(clone,checked_at=PREPARATION_CHECKED_AT)


def test_short_window_uses_shanghai_day_and_past_clock_is_not_relabelled(retained_source):
    with pytest.raises(ValueError,match="短窗已结束"):
        prepare.build_bundle(retained_source,checked_at="2026-10-30T16:30:00Z")
    with pytest.raises((ValueError,ResearchBlocked)):
        prepare.build_bundle(retained_source,checked_at="2026-10-23T21:30:00+08:00")


def test_existing_or_application_output_is_never_overwritten(retained_source,tmp_path):
    existing=tmp_path/"existing";existing.mkdir();(existing/"sentinel").write_text("keep")
    with pytest.raises(FileExistsError):prepare.prepare_daily(existing,retained_source,checked_at=PREPARATION_CHECKED_AT)
    assert (existing/"sentinel").read_text()=="keep"
    with pytest.raises(ValueError,match="不能写入"):
        prepare.prepare_daily(retained_source/"new-output",retained_source,checked_at=PREPARATION_CHECKED_AT)
    with pytest.raises(ValueError,match="不能写入"):
        prepare.prepare_daily(prepare.ROOT/"workspaces/new-output",retained_source,checked_at=PREPARATION_CHECKED_AT)


def test_retained_path_cannot_escape_or_borrow_a_symlink(tmp_path):
    root=tmp_path/"root";root.mkdir();other=tmp_path/"other";other.write_bytes(b"original")
    with pytest.raises(ValueError,match="路径越界"):prepare.checked_file(root,"../other")
    (root/"linked").symlink_to(other)
    with pytest.raises(ValueError,match="符号链接"):prepare.checked_file(root,"linked")


def test_current_incomplete_corporate_terms_prevent_no_event_claim(retained_source,tmp_path,monkeypatch):
    real_normalize=prepare.normalize_dividend_rows
    def current_issue(*args,**kwargs):
        parsed=deepcopy(real_normalize(*args,**kwargs))
        parsed["issues"].append({"code":"corporate_terms_unknown","security_id":prepare.SID,
                                 "dates":{"record_date":"20261026","ex_date":"20261027"}})
        return parsed
    monkeypatch.setattr(prepare,"normalize_dividend_rows",current_issue)
    output=tmp_path/"prepared"
    with pytest.raises(ValueError,match="待独立核验"):
        prepare.prepare_daily(output,retained_source,checked_at=PREPARATION_CHECKED_AT)
    assert not output.exists()


def test_credential_bearing_wire_payload_is_not_preserved():
    from lqw.migration import MigrationError
    raw=canonical({"code":0,"data":{"fields":[],"items":[]},"nested":{"api_key":"sentinel-secret"}}).encode()
    with pytest.raises(MigrationError):prepare.wire(raw)


def test_short_provider_page_with_continuation_is_not_complete():
    raw=canonical({"code":0,"data":{"fields":["ts_code"],"items":[[prepare.CODE]],"has_more":True}}).encode()
    with pytest.raises(ValueError,match="后续分页"):prepare.wire(raw)
