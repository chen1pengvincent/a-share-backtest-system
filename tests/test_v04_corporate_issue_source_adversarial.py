"""Independent original-fact and observation-time counterexamples."""
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from pathlib import Path

import pytest

from lqw import v04_corporate as corporate, v04_execution as execution
from lqw.contracts import ResearchBlocked
from lqw.store import Store
from lqw.store import canonical, digest
from lqw import v04_service as service
from lqw.migration import MigrationError, export_workspace, import_workspace
from lqw.v04_corporate_evidence import MARKET_CHECK, issue_identity
from test_v04_corporate_actions import row, source, account, action, dataset
from test_v04_corporate_issue_scope import issue_dataset
from test_v04_execution import T, E, NEXT, lot, opening, config
from test_v04_adversarial import v04_api_client
from test_v04_corporate_ui import unprocessed, upload
from test_v04_migration import rewrite_archive


def normalized(raw, proof=None):
    result = corporate.normalize_dividend_rows([raw], security_map={"A": "000001.SZ"}, source=proof or source())
    assert not result["actions"] and len(result["issues"]) == 1
    return result["issues"][0]


def terms(**changes):
    return {"kind": "distribution", "record_date": T, "ex_date": E, "pay_date": NEXT,
        "retained_ratio": "1", "bonus_ratio": "0", "cash_gross_per_share": "1",
        "taxable_stock_per_share": "0", **changes}


def test_reacquired_same_raw_issue_has_stable_identity_without_losing_original():
    raw = row(cash_div_tax=None)
    first = normalized(raw)
    proof = source(NEXT); proof["id"] = "new-receipt-of-identical-row"
    second = corporate.normalize_dividend_rows([row(ts_code="999999.SZ"), raw],
        security_map={"A": "000001.SZ"}, source=proof)["issues"][0]
    assert first["raw_row"]["row_index"] != second["raw_row"]["row_index"]
    assert first["sources"] != second["sources"]
    assert issue_identity(first) == issue_identity(second)
    different = normalized(row(cash_div_tax=None, stk_div="0.1", stk_bo_rate="0.1"))
    assert issue_identity(first) != issue_identity(different)


def test_missing_payment_date_does_not_authorize_replacing_known_gross_cash():
    value = normalized(row(pay_date=None, cash_div_tax="1"))
    with pytest.raises(ResearchBlocked):
        corporate.complete_source_issue(value, terms(cash_gross_per_share="9"), source=source())


def test_missing_cash_does_not_authorize_replacing_known_share_ratio():
    value = normalized(row(cash_div_tax=None, stk_div="0.5", stk_bo_rate="0.5", div_listdate="20261026"))
    with pytest.raises(ResearchBlocked):
        corporate.complete_source_issue(value, terms(bonus_ratio="1", share_available_date=NEXT), source=source())


def test_completed_terms_cannot_use_replaced_raw_row_with_original_hash():
    value = normalized(row(pay_date=None, cash_div_tax="1"))
    value["original_row"] = row(pay_date=None, cash_div_tax="9")
    with pytest.raises(ResearchBlocked):
        corporate.complete_source_issue(value, terms(cash_gross_per_share="9"), source=source())


@pytest.mark.parametrize("change", ["missing_original", "wrong_raw_hash"])
def test_completion_requires_the_retained_original_and_its_exact_hash(change):
    value = normalized(row(pay_date=None, cash_div_tax="1"))
    if change == "missing_original":
        value.pop("original_row")
    else:
        value["raw_row"]["row_sha256"] = "0" * 64
    with pytest.raises(ResearchBlocked):
        corporate.complete_source_issue(value, terms(), source=source())


def test_numerically_equal_completed_terms_preserve_known_fact():
    value = normalized(row(pay_date=None, cash_div_tax="1"))
    action = corporate.complete_source_issue(value, terms(cash_gross_per_share="1.00", bonus_ratio="0.0"), source=source())
    assert Decimal(action["cash_gross_per_share"]) == 1
    assert Decimal(action["bonus_ratio"]) == 0


@pytest.mark.parametrize("late_field", ["all", "validated_at"])
def test_later_observed_completion_cannot_clear_an_earlier_business_day(tmp_path, late_field):
    store = Store(tmp_path)
    account(store)
    value = normalized(row(cash_div_tax=None))
    corporate.process(store, issue_dataset(value), "account", T, phase="after_close")
    before = execution.get_account(store, "account")
    proof = source(NEXT if late_field == "all" else T)
    proof["id"] = "completion-original"
    if late_field == "validated_at":
        proof[late_field] = NEXT + "T14:00:00+08:00"
    action = corporate.complete_source_issue(value, terms(), source=proof)
    with pytest.raises(ResearchBlocked):
        corporate.preview_review_action(store, "account", action=action,
            review_ids=list(before["corporate_blocks"]), evidence={"reason": "完整原件", "source_refs": [proof["id"]]},
            effective_date=T, business_event_id="earlier-than-proof", source_issue=value,
            registration=corporate.registration_snapshot(store, "account", "A", T))
    assert execution.get_account(store, "account") == before


def test_opening_flags_require_the_named_originals_of_the_applied_revision(tmp_path):
    store = Store(tmp_path); account(store, lots=[lot(quantity=200)])
    item = action(stk_div="0.5", stk_co_rate="0.5", div_listdate="20261026", cash_div_tax="0")
    item.update(taxable_stock_per_share="0", tax_treatment_source_refs=["raw-dividend"], bonus_tax_acquisition_date=E)
    item["revision_id"] = corporate._action_revision(item)
    data = dataset([item])
    corporate.process(store, data, "account", T, phase="after_close")
    corporate.process(store, data, "account", E, phase="before_open")
    state = execution.get_account(store, "account")
    rows = opening("A")
    rows["A"].update(corporate_action_pending=True, share_unit_changed=True,
        corporate_action_check={"schema_version": MARKET_CHECK, "date": E,
            "effect_revisions": [item["revision_id"]], "unresolved": False,
            "source_refs": ["raw-dividend"], "coverage_complete": True, "unresolved_issue_ids": []})
    assert not corporate.opening_after_actions(data, state, E, rows)["A"]["corporate_action_pending"]
    rows["A"]["corporate_action_check"]["source_refs"] = ["never-registered-original"]
    result = corporate.opening_after_actions(data, state, E, rows)["A"]
    assert result["corporate_action_pending"] and result["share_unit_changed"]
    rows["A"]["corporate_action_check"]["source_refs"] = ["raw-dividend"]
    data.data["corporate_scan_coverage"] = {"start_date": T, "end_date": E, "complete": False,
        "date_fields": ["ann_date", "imp_ann_date"], "source_refs": ["raw-dividend"]}
    result = corporate.opening_after_actions(data, state, E, rows)["A"]
    assert result["corporate_action_pending"] and result["share_unit_changed"]


@pytest.mark.parametrize("change", ["known_cash", "earlier_date", "discard_original"])
def test_rehashed_issue_preview_cannot_rewrite_facts_or_observation_time(v04_api_client, tmp_path, change):
    client, store = v04_api_client
    initial, _ = unprocessed(store)
    data = service.load_dataset(store, initial["id"])
    value = normalized(row(pay_date=None, cash_div_tax="1"))
    data.data["corporate_actions"] = []
    data.data["corporate_action_issues"] = [value]
    saved = service.save_dataset(store, data.data)
    corporate.process(store, service.load_dataset(store, saved["id"]), "review-account", T, phase="after_close")
    state = execution.get_account(store, "review-account")
    proof = upload(client).json()
    request = {"dataset_id": saved["id"], "source_issue_id": issue_identity(value), "security_id": "A",
        "source_id": proof["id"], "terms": terms(), "review_ids": list(state["corporate_blocks"]),
        "reason": "补全缺失派息日期，原每股现金保持不变", "effective_date": NEXT,
        "business_event_id": "independent-source-preview"}
    response = client.post("/api/v1/v04/accounts/review-account/corporate/preview", json=request)
    assert response.status_code == 200, response.text
    preview = response.json()
    archive = Path(export_workspace(store)["path"])
    def edit(db, members):
        value = json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (preview["id"],)).fetchone()[0])
        if change == "known_cash":
            value["terms"]["cash_gross_per_share"] = "9"
            action = value["request"]["action"]
            action["cash_gross_per_share"] = "9"
            action["revision_id"] = corporate._action_revision(action)
            value["event"]["action"] = deepcopy(action)
            value["impact"]["new_revision_id"] = action["revision_id"]
        elif change == "earlier_date":
            value["request"]["effective_date"] = T
            value["event"]["date"] = T
        else:
            value["request"]["source_issue"].pop("original_row")
            value["event"]["source_issue"].pop("original_row")
        raw = canonical(value)
        db.execute("UPDATE documents SET id=?,payload=?,payload_sha256=? WHERE id=?",
            ("v04-corporate-preview-" + digest(value), raw, hashlib.sha256(raw.encode()).hexdigest(), preview["id"]))
    poisoned = rewrite_archive(archive, tmp_path / (change + ".zip"), edit)
    with pytest.raises(MigrationError):
        import_workspace(poisoned, tmp_path / (change + "-restored"))
    assert execution.get_account(store, "review-account") == state


@pytest.mark.parametrize("evidence_kind", ["latest_series", "reconstructed"])
@pytest.mark.parametrize("date_fields", [
    {"ann_date": "20261022", "imp_ann_date": None},
    {"ann_date": "20261020", "imp_ann_date": "20261022"},
])
def test_historical_issue_needs_an_earlier_implementation_notice(tmp_path, evidence_kind, date_fields):
    store = Store(tmp_path)
    execution.create_account(store, account_id="account", initial_cash="1000", initial_lots=[lot()],
        execution_config=config(), strategy_family_id="family", evidence="latest_exploration",
        corporate_policy={"tax_profile": "cn_individual_a_share"})
    value = normalized(row(cash_div_tax=None, **date_fields), {**source(NEXT), "evidence_kind": evidence_kind})
    data = issue_dataset(value)
    data.data["evidence_kind"] = evidence_kind
    before = execution.get_account(store, "account")
    corporate.process(store, data, "account", T, phase="after_close")
    assert execution.get_account(store, "account") == before


def test_historical_issue_keeps_earlier_original_date_as_explicit_reconstruction(tmp_path):
    store = Store(tmp_path)
    execution.create_account(store, account_id="account", initial_cash="1000", initial_lots=[lot()],
        execution_config=config(), strategy_family_id="family", evidence="latest_exploration",
        corporate_policy={"tax_profile": "cn_individual_a_share"})
    value = normalized(row(cash_div_tax=None), {**source(NEXT), "evidence_kind": "latest_series"})
    data = issue_dataset(value); data.data["evidence_kind"] = "latest_series"
    corporate.process(store, data, "account", T, phase="after_close")
    events = corporate.account_events(store, "account")
    assert len(execution.get_account(store, "account")["corporate_blocks"]) == 1
    assert events[-1]["details"]["event"]["source_issue"]["sources"][0]["acquired_at"] == source(NEXT)["acquired_at"]
    assert corporate.validate_stage_evidence(events[:-1], events[-1]["details"]["event"], account_id="account")


@pytest.mark.parametrize("change", ["missing_original", "wrong_original_hash", "date_only_tag", "wrong_source_kind", "wrong_account_kind"])
def test_historical_issue_cannot_acquire_an_exception_from_an_unbound_tag(tmp_path, change):
    store = Store(tmp_path)
    execution.create_account(store, account_id="account", initial_cash="1000", initial_lots=[lot()],
        execution_config=config(), strategy_family_id="family",
        evidence="synthetic" if change == "wrong_account_kind" else "latest_exploration",
        corporate_policy={"tax_profile": "cn_individual_a_share"})
    proof = {**source(NEXT), "evidence_kind": "synthetic" if change == "wrong_source_kind" else "latest_series"}
    value = normalized(row(cash_div_tax=None, imp_ann_date="20261022" if change == "date_only_tag" else "20261021"), proof)
    if change == "missing_original":
        value.pop("original_row")
    elif change == "wrong_original_hash":
        value["raw_row"]["row_sha256"] = "0" * 64
    elif change == "date_only_tag":
        value["dates"]["imp_ann_date"] = "20261021"
    data = issue_dataset(value); data.data["evidence_kind"] = "latest_series"
    before = execution.get_account(store, "account")
    corporate.process(store, data, "account", T, phase="after_close")
    assert execution.get_account(store, "account") == before


@pytest.mark.parametrize("second_notice,expected_blocks", [("20261020", 1), ("20261022", 0), ("20261023", 0)])
def test_conflicting_historical_versions_need_every_implementation_notice_before_day(tmp_path, second_notice, expected_blocks):
    store = Store(tmp_path)
    execution.create_account(store, account_id="account", initial_cash="1000", initial_lots=[lot()],
        execution_config=config(), strategy_family_id="family", evidence="latest_exploration",
        corporate_policy={"tax_profile": "cn_individual_a_share"})
    first = action(supplied={**source(NEXT), "id": "first-original", "evidence_kind": "latest_series"})
    second = action(supplied={**source(NEXT), "id": "second-original", "evidence_kind": "latest_series"},
        cash_div_tax="2", imp_ann_date=second_notice)
    combined = corporate.merge_actions([first], [second])
    assert not combined["actions"] and len(combined["issues"]) == 1
    value = combined["issues"][0]
    assert len(value["conflicting_actions"]) == 2
    assert set(value["source_refs"]) == {"first-original", "second-original"}
    data = issue_dataset(value); data.data["evidence_kind"] = "latest_series"
    corporate.process(store, data, "account", T, phase="after_close")
    state = execution.get_account(store, "account")
    assert len(state["corporate_blocks"]) == expected_blocks
    if expected_blocks:
        events = corporate.account_events(store, "account")
        assert corporate.validate_stage_evidence(events[:-1], events[-1]["details"]["event"], account_id="account")


def test_saved_block_cannot_replace_observed_original_with_a_future_receipt(tmp_path):
    store = Store(tmp_path); account(store)
    corporate.process(store, issue_dataset(normalized(row(cash_div_tax=None))), "account", T, phase="after_close")
    events = corporate.account_events(store, "account")
    event = deepcopy(events[-1]["details"]["event"])
    event["source_issue"]["sources"] = [source(NEXT)]
    event["block"]["source_issue"]["sources"] = [source(NEXT)]
    with pytest.raises(ResearchBlocked):
        corporate.validate_stage_evidence(events[:-1], event, account_id="account")


def test_rehashed_block_journal_cannot_import_a_future_original(tmp_path):
    store = Store(tmp_path / "source")
    initial, _ = unprocessed(store)
    data = service.load_dataset(store, initial["id"])
    value = normalized(row(cash_div_tax=None))
    data.data["corporate_actions"] = []
    data.data["corporate_action_issues"] = [value]
    saved = service.save_dataset(store, data.data)
    corporate.process(store, service.load_dataset(store, saved["id"]), "review-account", T, phase="after_close")
    events = corporate.account_events(store, "review-account")
    last = events[-1]
    old_id = last["state"]["last_event_id"]
    old_event = last["details"]["event"]
    new_event = deepcopy(old_event)
    new_event["source_issue"]["sources"] = [source(NEXT)]
    new_event["block"]["source_issue"]["sources"] = [source(NEXT)]
    new_id = (execution._prefix("review-account") + f'{last["sequence"]:012d}-'
        + digest([last["event_type"], last["business_event_id"], {"event": new_event}])[:16])
    archive = Path(export_workspace(store)["path"])

    def rewrite(value):
        if value == old_event:
            return deepcopy(new_event)
        if value == old_event["block"]:
            return deepcopy(new_event["block"])
        if value == old_id:
            return new_id
        if isinstance(value, dict):
            return {key: rewrite(item) for key, item in value.items()}
        if isinstance(value, list):
            return [rewrite(item) for item in value]
        return value

    def edit(db, members):
        for identity, payload in db.execute("SELECT id,payload FROM documents").fetchall():
            updated = rewrite(json.loads(payload))
            if updated.get("operation") == "account_event":
                updated["request_sha256"] = digest(new_event)
            raw = canonical(updated)
            db.execute("UPDATE documents SET id=?,payload=?,payload_sha256=? WHERE id=?",
                (new_id if identity == old_id else identity, raw, hashlib.sha256(raw.encode()).hexdigest(), identity))
    poisoned = rewrite_archive(archive, tmp_path / "future-block.zip", edit)
    with pytest.raises(MigrationError):
        import_workspace(poisoned, tmp_path / "restored")
