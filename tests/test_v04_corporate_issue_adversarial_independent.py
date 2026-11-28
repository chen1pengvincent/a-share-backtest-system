"""Independent counterexamples for source-issue ownership and recovery scope."""
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from lqw import v04_corporate as corporate, v04_execution as execution
from lqw import v04_corporate_ui as ui, v04_service as service
from lqw.contracts import ResearchBlocked
from lqw.migration import MigrationError, export_workspace, import_workspace
from lqw.store import Store, canonical, digest
from lqw.v04_corporate_evidence import MARKET_CHECK, issue_identity
from test_v04_adversarial import v04_api_client
from test_v04_corporate_actions import account, action, check_journal, dataset, source, row
from test_v04_corporate_issue_scope import issue, issue_dataset
from test_v04_corporate_ui import unprocessed, upload
from test_v04_execution import lot, opening, draft, sell, T, E, NEXT
from test_v04_migration import rewrite_archive


def completion_terms():
    return {"kind": "distribution", "record_date": T, "ex_date": E, "pay_date": NEXT,
        "retained_ratio": "1", "bonus_ratio": "0", "cash_gross_per_share": "1", "taxable_stock_per_share": "0"}


def source_issue_preview(client, store):
    original, _ = unprocessed(store)
    data = service.load_dataset(store, original["id"])
    value = issue()
    data.data["corporate_actions"] = []
    data.data["corporate_action_issues"] = [value]
    saved = service.save_dataset(store, data.data)
    data = service.load_dataset(store, saved["id"])
    corporate.process(store, data, "review-account", T, phase="after_close")
    state = execution.get_account(store, "review-account")
    proof = upload(client).json()
    request = {"dataset_id": saved["id"], "source_issue_id": issue_identity(value), "security_id": "A",
        "source_id": proof["id"], "terms": completion_terms(), "review_ids": list(state["corporate_blocks"]),
        "reason": "独立核验完整补证与中断恢复", "effective_date": NEXT, "business_event_id": "independent-complete-issue"}
    preview = ui.preview(store, "review-account", request)
    assert execution.get_account(store, "review-account") == state
    return data, value, proof, preview, state


def test_global_issue_does_not_inherit_another_securitys_older_exposure(tmp_path):
    store = Store(tmp_path)
    old = lot()
    new = lot("B-v1", "B")
    new.update(buy_date="2026-10-22", sellable_date="2026-10-23")
    account(store, lots=[old, new])
    unknown_security = issue(record_date=None, ex_date="20261021")
    unknown_security["security_id"] = None
    data = issue_dataset(unknown_security)
    data.securities["B"] = {}

    corporate.process(store, data, "account", T, phase="after_close")

    state = execution.get_account(store, "account")
    assert {value["security_id"] for value in state["corporate_blocks"].values()} == {"A"}
    assert check_journal(store)["status"] == "verified"


@pytest.mark.parametrize("operation", ["preview_review_action", "review_action"])
def test_future_completion_source_cannot_clear_current_source_issue(tmp_path, operation):
    store = Store(tmp_path)
    account(store)
    value = issue()
    corporate.process(store, issue_dataset(value), "account", T, phase="after_close")
    before = execution.get_account(store, "account")
    future = {**source(NEXT), "id": "future-completion-proof"}
    terms = {"kind": "distribution", "record_date": T, "ex_date": E, "pay_date": NEXT,
        "retained_ratio": "1", "bonus_ratio": "0", "cash_gross_per_share": "1", "taxable_stock_per_share": "0"}
    action = corporate.complete_source_issue(value, terms, source=future)

    with pytest.raises(ResearchBlocked):
        getattr(corporate, operation)(store, "account", action=action,
            review_ids=list(before["corporate_blocks"]),
            evidence={"reason": "明确的未来来源反例", "source_refs": [future["id"]]},
            effective_date=T, business_event_id="future-completion", source_issue=value,
            registration=corporate.registration_snapshot(store, "account", "A", T))

    assert execution.get_account(store, "account") == before


@pytest.mark.parametrize("bonus,transfer,supplied", [("0.5", "0.5", "0"), ("0.5", "0.5", "1.1"), ("0.5", None, "0.4")])
def test_missing_stock_total_cannot_erase_or_contradict_known_components(bonus, transfer, supplied):
    parsed = corporate.normalize_dividend_rows([row(stk_div=None, stk_bo_rate=bonus, stk_co_rate=transfer)],
        security_map={"A": "000001.SZ"}, source=source())
    value = parsed["issues"][0]
    terms = {"kind": "distribution", "record_date": T, "ex_date": E, "pay_date": NEXT,
        "share_available_date": NEXT, "retained_ratio": "1", "bonus_ratio": supplied,
        "cash_gross_per_share": "1", "taxable_stock_per_share": "0", "bonus_tax_acquisition_date": E}

    with pytest.raises(ResearchBlocked):
        corporate.complete_source_issue(value, terms, source=source())


def test_global_issue_resolution_is_bound_to_one_security(tmp_path):
    store = Store(tmp_path)
    account(store, lots=[lot(), lot("B-v1", "B")])
    value = issue()
    value["security_id"] = None
    data = issue_dataset(value)
    data.securities["B"] = {}
    corporate.process(store, data, "account", T, phase="after_close")
    before = execution.get_account(store, "account")
    blocks = {block["security_id"]: key for key, block in before["corporate_blocks"].items()}
    assert set(blocks) == {"A", "B"}
    completed = corporate.complete_source_issue(value, completion_terms(), source=source(), security_id="A")
    request = dict(action=completed, review_ids=[blocks["B"]], source_issue=value,
        registration=corporate.registration_snapshot(store, "account", "A", T),
        evidence={"reason": "证券归属反例", "source_refs": ["raw-dividend"]},
        effective_date=T, business_event_id="independent-global-A")
    with pytest.raises(ResearchBlocked):
        corporate.review_action(store, "account", **request)
    assert execution.get_account(store, "account") == before
    request["review_ids"] = [blocks["A"]]
    corporate.review_action(store, "account", **request)
    after = execution.get_account(store, "account")
    assert set(after["corporate_blocks"]) == {blocks["B"]}
    assert [(review["resolved_issue_id"], review["security_id"]) for review in after["corporate_reviews"]] == [(issue_identity(value), "A")]
    corporate.process(store, data, "account", NEXT, phase="after_close")
    final = execution.get_account(store, "account")
    assert Decimal(final["cash"]) == Decimal(before["cash"]) + 100
    assert set(final["corporate_blocks"]) == {blocks["B"]}
    assert check_journal(store)["status"] == "verified"


@pytest.mark.parametrize("failure_point", ["registration_saved", "account_committed"])
def test_completed_source_issue_recovers_across_move_without_double_payment(v04_api_client, tmp_path, failure_point):
    client, store = v04_api_client
    data, value, proof, preview, before = source_issue_preview(client, store)
    if failure_point == "registration_saved":
        target, name = execution, "record_account_event"
        def interrupted(*args, **kwargs):
            raise RuntimeError("independent simulated interruption before account commit")
    else:
        target, name = store, "add_document"
        original_add = store.add_document
        def interrupted(kind, *args, **kwargs):
            if kind == "v04_corporate_applied":
                raise RuntimeError("independent simulated interruption after account commit")
            return original_add(kind, *args, **kwargs)
    with patch.object(target, name, side_effect=interrupted), pytest.raises(RuntimeError):
        ui.apply_preview(store, "review-account", preview["id"])
    interrupted_state = execution.get_account(store, "review-account")
    assert len(store.documents("v04_entitlement_registration")) == 1
    assert interrupted_state["revision"] == before["revision"] + (failure_point == "account_committed")
    assert interrupted_state["cash"] == before["cash"]
    assert not store.documents("v04_corporate_applied")
    archive = Path(export_workspace(store)["path"])
    moved = import_workspace(archive, tmp_path / "restored")
    restored = Store(moved["path"])
    result = ui.apply_preview(restored, "review-account", preview["id"])
    assert ui.apply_preview(restored, "review-account", preview["id"]) == result
    committed = execution.get_account(restored, "review-account")
    assert committed["revision"] == before["revision"] + 1
    assert not committed["corporate_blocks"] and committed["cash"] == before["cash"]
    recovered_data = service.load_dataset(restored, preview["dataset_id"])
    corporate.process(restored, recovered_data, "review-account", NEXT, phase="after_close")
    final = execution.get_account(restored, "review-account")
    assert Decimal(final["cash"]) == Decimal(before["cash"]) + 200
    corporate.process(restored, recovered_data, "review-account", NEXT, phase="after_close")
    assert execution.get_account(restored, "review-account") == final
    assert ui.apply_preview(restored, "review-account", preview["id"]) == result
    assert execution.get_account(restored, "review-account") == final
    assert len(restored.documents("v04_entitlement_registration")) == 1
    assert len(final["corporate_reviews"]) == 1
    assert check_journal(restored)["status"] == "verified"


@pytest.mark.parametrize("poison", ["known_term", "original_row", "registration"])
def test_rehashed_completion_preview_cannot_replace_known_terms_or_registration(v04_api_client, tmp_path, poison):
    client, store = v04_api_client
    data, value, proof, preview, _ = source_issue_preview(client, store)
    archive = Path(export_workspace(store)["path"])
    def edit(db, members):
        payload = json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (preview["id"],)).fetchone()[0])
        if poison == "known_term":
            payload["terms"]["bonus_ratio"] = "0.1"
            payload["terms"]["share_available_date"] = NEXT
            payload["terms"]["bonus_tax_acquisition_date"] = E
            for target in (payload["request"]["action"], payload["event"]["action"]):
                target.update(bonus_ratio="0.1", share_available_date=NEXT, bonus_tax_acquisition_date=E)
                target["revision_id"] = corporate._action_revision(target)
        elif poison == "original_row":
            for target in (payload["request"]["source_issue"], payload["event"]["source_issue"]):
                target["original_row"]["stk_div"] = "0.1"
        else:
            for target in (payload["request"]["registration"], payload["event"]["registration"]):
                target["quantity"] += 1
        encoded = canonical(payload)
        db.execute("UPDATE documents SET id=?,payload=?,payload_sha256=? WHERE id=?",
            ("v04-corporate-preview-" + digest(payload), encoded, hashlib.sha256(encoded.encode()).hexdigest(), preview["id"]))
    forged = rewrite_archive(archive, tmp_path / (poison + ".zip"), edit)
    with pytest.raises(MigrationError):
        import_workspace(forged, tmp_path / (poison + "-destination"))


def test_opening_settlement_is_stable_only_while_economic_revision_is_unchanged(tmp_path):
    store = Store(tmp_path)
    account(store)
    original = action(cash_div_tax="1")
    data = dataset([original])
    corporate.process(store, data, "account", T, phase="after_close")
    corporate.process(store, data, "account", E, phase="before_open")
    state = execution.get_account(store, "account")
    market = opening("A")
    market["A"].update(corporate_action_pending=True, share_unit_changed=False,
        corporate_action_check={"schema_version": MARKET_CHECK, "date": E,
            "effect_revisions": [original["revision_id"]], "unresolved": False,
            "source_refs": ["raw-dividend"], "coverage_complete": True, "unresolved_issue_ids": []})
    first = corporate.opening_after_actions(data, state, E, market)
    assert first["A"]["corporate_action_pending"] is False
    config = deepcopy(state["execution_config"])
    config["minimum_commission"] = "7"
    execution.configure_account(store, "account", config, business_event_id="independent-unrelated-config", effective_date=E)
    changed = execution.get_account(store, "account")
    assert changed["last_event_id"] != state["last_event_id"]
    assert corporate.opening_after_actions(data, changed, E, market) == first
    revised = action(cash_div_tax="2")
    assert revised["event_id"] == original["event_id"] and revised["revision_id"] != original["revision_id"]
    revised_market = deepcopy(market)
    revised_market["A"]["corporate_action_check"]["effect_revisions"] = [revised["revision_id"]]
    assert corporate.opening_after_actions(dataset([revised]), changed, E, revised_market)["A"]["corporate_action_pending"] is True
    corporate.process(store, dataset([revised]), "account", E, phase="before_open")
    blocked = execution.get_account(store, "account")
    assert {value["reason"] for value in blocked["corporate_blocks"].values()} == {"corporate_revision_conflict"}
    assert corporate.opening_after_actions(data, blocked, E, market)["A"]["corporate_action_pending"] is True
    assert check_journal(store)["status"] == "verified"


@pytest.mark.parametrize("bonus", ["0", "0.5"])
def test_late_completion_reconstructs_sold_cash_right_but_does_not_rewrite_sold_shares(tmp_path, bonus):
    store = Store(tmp_path)
    initial = account(store)
    execution.publish_plan(store, draft(initial, sells=[sell()]), business_event_id="independent-before-notice-exit")
    execution.execute_open(store, "account", E, opening("A"), business_event_id="independent-before-notice-sale")
    value = issue(stk_div=bonus, stk_co_rate=bonus, div_listdate="20261026" if bonus != "0" else None)
    data = issue_dataset(value)
    corporate.process(store, data, "account", NEXT, phase="after_close")
    before = execution.get_account(store, "account")
    assert not before["lots"] and before["tax_sales"] and len(before["corporate_blocks"]) == 1
    terms = completion_terms()
    terms["bonus_ratio"] = bonus
    if bonus != "0":
        terms.update(share_available_date=NEXT, bonus_tax_acquisition_date=E)
    completed = corporate.complete_source_issue(value, terms, source=source(NEXT))
    request = dict(action=completed, review_ids=list(before["corporate_blocks"]), source_issue=value,
        registration=corporate.registration_snapshot(store, "account", "A", T),
        evidence={"reason": "已卖空旧权益迟到补证", "source_refs": ["raw-dividend"]},
        effective_date=NEXT, business_event_id="independent-late-completion")
    assert request["registration"]["quantity"] == 100
    if bonus != "0":
        for operation in (corporate.preview_review_action, corporate.review_action):
            with pytest.raises(ResearchBlocked):
                operation(store, "account", **request)
        assert execution.get_account(store, "account") == before
        assert not store.documents("v04_entitlement_registration")
    else:
        corporate.review_action(store, "account", **request)
        corporate.process(store, data, "account", NEXT, phase="after_close")
        final = execution.get_account(store, "account")
        right = final["corporate_rights"][completed["event_id"]]
        assert not final["lots"] and not final["corporate_blocks"]
        assert Decimal(final["cash"]) == Decimal(before["cash"]) + 80
        assert right["paid"] and right["tax_paid"] == "20.00"
        corporate.process(store, data, "account", NEXT, phase="after_close")
        assert execution.get_account(store, "account") == final
    assert check_journal(store)["status"] == "verified"
