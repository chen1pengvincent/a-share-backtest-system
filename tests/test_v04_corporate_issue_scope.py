"""Old incomplete originals and today's actual settlement are different gates."""
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import pytest

from lqw import v04_corporate as corporate, v04_corporate_ui as ui
from lqw import v04_execution as execution, v04_service as service
from lqw.contracts import ResearchBlocked
from lqw.store import Store
from lqw.v04_corporate_evidence import MARKET_CHECK, issue_affects_market, issue_identity, validate_market_check
from lqw.migration import export_workspace, import_workspace
from lqw.v04_inputs import Dataset
from test_v04_adversarial import bar
from test_v04_adversarial import v04_api_client
from test_v04_corporate_actions import action, account, dataset, row, source, check_journal
from test_v04_corporate_ui import unprocessed, upload
from test_v04_execution import lot, draft, sell, opening, config, T, E, NEXT


def issue(**changes):
    parsed = corporate.normalize_dividend_rows([row(cash_div_tax=None, **changes)],
        security_map={"A": "000001.SZ"}, source=source())
    assert not parsed["actions"]
    return parsed["issues"][0]


def issue_dataset(value):
    return SimpleNamespace(data={"corporate_actions": [], "corporate_action_issues": [value]},
        securities={"A": {}}, calendar=[T, E, NEXT], identity="test-source")


def test_old_missing_terms_are_not_a_future_ex_rights_price_change():
    value = issue(record_date="19960603", ex_date="19960604", pay_date=None)
    assert issue_affects_market(value, "1996-06-04")
    assert not issue_affects_market(value, "2023-01-03")
    assert issue_affects_market({"dates": {}}, "2023-01-03")
    assert not issue_affects_market({"dates": {"record_date": "20230104"}}, "2023-01-03")


def transfer_issue():
    return {'code': 'corporate_row_incomplete', 'security_id': 'A',
        'dates': {'record_date': '20230103', 'ex_date': None}, 'source_refs': ['issuer-original'],
        'market_resolution': {'kind': 'completed_existing_share_transfer', 'security_id': 'A',
            'record_date': '2023-01-03', 'completed_on': '2023-01-04',
            'issuer_cash_per_share': '0', 'issuer_shares_before': '1000000',
            'issuer_shares_after': '1000000', 'source_refs': ['issuer-original']}}


def test_completed_existing_share_transfer_bounds_market_effect_but_not_account_rights():
    from lqw.v04_corporate_evidence import issue_may_affect_account
    value = transfer_issue()
    assert issue_affects_market(value, '2023-01-04')
    assert not issue_affects_market(value, '2023-01-05')
    assert value['dates']['ex_date'] is None
    assert issue_may_affect_account(value, {'lots': [{'security_id': 'A'}]}, '2023-01-05', phase='after_close')


@pytest.mark.parametrize('field,value', [('issuer_shares_after', '1100000'), ('issuer_cash_per_share', '.1'),
    ('source_refs', ['unregistered']), ('record_date', '2023-01-02'), ('security_id', 'B')])
def test_transfer_resolution_cannot_hide_conflicting_terms_or_unbound_evidence(field, value):
    item = transfer_issue()
    item['market_resolution'][field] = value
    with pytest.raises(ResearchBlocked, match='市场影响边界'):
        issue_affects_market(item, '2023-01-05')


def no_ex_rights_issue():
    value = transfer_issue()
    value['market_resolution'] = {'kind': 'issuer_confirmed_no_ex_rights', 'security_id': 'A',
        'record_date': '2023-01-03', 'announced_on': '2023-01-02', 'price_adjustment': False,
        'issuer_cash_per_share': '0', 'source_refs': ['issuer-original']}
    return value


def test_explicit_no_ex_rights_does_not_invent_a_date_or_settle_account_rights():
    from lqw.v04_corporate_evidence import issue_may_affect_account
    value = no_ex_rights_issue()
    assert not issue_affects_market(value, '2023-01-04')
    assert not issue_affects_market(value, '2026-01-05')
    assert value['dates']['ex_date'] is None
    assert issue_may_affect_account(value, {'lots': [{'security_id': 'A'}]}, '2023-01-04', phase='after_close')
    unreviewed = deepcopy(value); unreviewed.pop('market_resolution')
    assert issue_affects_market(unreviewed, '2023-01-04')
    share_reform = {**value, 'code': 'corporate_terms_unknown'}
    assert not issue_affects_market(share_reform, '2023-01-04')
    assert issue_may_affect_account(share_reform, {'lots': [{'security_id': 'A'}]}, '2023-01-04', phase='after_close')


@pytest.mark.parametrize('field,value', [('price_adjustment', True), ('price_adjustment', 0),
    ('issuer_cash_per_share', '.1'), ('source_refs', []), ('source_refs', ['unregistered']),
    ('record_date', '2023-01-04'), ('announced_on', '2023-01-05'), ('security_id', 'B')])
def test_no_ex_rights_rejects_conflicts_or_unbound_original(field, value):
    item = no_ex_rights_issue(); item['market_resolution'][field] = value
    with pytest.raises(ResearchBlocked, match='市场影响边界'):
        issue_affects_market(item, '2023-01-06')


@pytest.mark.parametrize('change', [{'original_row': {'cash_div_tax': '.2'}},
    {'code': 'corporate_terms_conflict'}, {'dates': {'record_date': '20230103', 'ex_date': '20230104'}}])
def test_no_ex_rights_does_not_override_known_cash_ex_date_or_conflict(change):
    with pytest.raises(ResearchBlocked, match='市场影响边界'):
        issue_affects_market({**no_ex_rights_issue(), **change}, '2023-01-06')


def completed_market_issue():
    value = transfer_issue()
    value['dates']['pay_date'] = '20230105'
    value['market_resolution'] = {'kind': 'issuer_confirmed_market_effect_completed', 'security_id': 'A',
        'record_date': '2023-01-03', 'completed_on': '2023-01-05',
        'event_type': 'external_cash_compensation', 'issuer_market_effect_complete': True,
        'source_refs': ['issuer-original']}
    return value


def test_completed_market_event_preserves_completion_day_and_account_unknowns():
    from lqw.v04_corporate_evidence import issue_may_affect_account
    value = completed_market_issue()
    assert issue_affects_market(value, '2023-01-04')
    assert issue_affects_market(value, '2023-01-05')
    assert not issue_affects_market(value, '2023-01-06')
    assert issue_may_affect_account(value, {'lots': [{'security_id': 'A'}]}, '2023-01-06', phase='after_close')
    assert value['dates']['ex_date'] is None


@pytest.mark.parametrize('field,value', [('completed_on', '2023-01-04'),
    ('event_type', 'ordinary_dividend'), ('issuer_market_effect_complete', 1),
    ('source_refs', []), ('source_refs', ['unregistered']), ('security_id', 'B'),
    ('record_date', None)])
def test_market_completion_cannot_precede_known_payment_or_hide_invalid_proof(field, value):
    item = completed_market_issue(); item['market_resolution'][field] = value
    with pytest.raises(ResearchBlocked, match='市场影响边界'):
        issue_affects_market(item, '2023-01-06')


def test_known_old_record_date_with_no_account_ownership_does_not_block_new_lot(tmp_path):
    store = Store(tmp_path); account(store)
    data = issue_dataset(issue(record_date="19960603", ex_date="19960604", pay_date=None))
    corporate.process(store, data, "account", T, phase="after_close")
    assert not execution.get_account(store, "account")["corporate_blocks"]
    assert check_journal(store)["status"] == "verified"


def test_multiple_issues_bind_each_new_ledger_tip_and_future_original_is_not_used(tmp_path):
    store = Store(tmp_path); account(store)
    first, second = issue(), issue(end_date="20251231")
    data = issue_dataset(first)
    data.data["corporate_action_issues"].append(second)
    corporate.process(store, data, "account", T, phase="after_close")
    assert len(execution.get_account(store, "account")["corporate_blocks"]) == 2
    assert check_journal(store)["status"] == "verified"
    other = Store(tmp_path / "future"); account(other)
    delayed = deepcopy(first); delayed["sources"] = [source(NEXT)]
    corporate.process(other, issue_dataset(delayed), "account", T, phase="after_close")
    assert not execution.get_account(other, "account")["corporate_blocks"]


def test_repeated_original_at_different_request_and_row_is_the_same_issue(tmp_path):
    store = Store(tmp_path); account(store)
    first = issue()
    later_source = {**source(), "id": "second-response", "acquired_at": T + "T18:00:00+08:00"}
    second = corporate.normalize_dividend_rows([row(div_proc="预案"), row(cash_div_tax=None)],
        security_map={"A": "000001.SZ"}, source=later_source)["issues"][0]
    assert first["raw_row"] != second["raw_row"]
    assert issue_identity(first) == issue_identity(second)
    corporate.process(store, issue_dataset(first), "account", T, phase="after_close")
    before = execution.get_account(store, "account")
    corporate.process(store, issue_dataset(second), "account", T, phase="after_close")
    assert execution.get_account(store, "account") == before
    assert next(iter(before["corporate_blocks"].values()))["source_issue"] == first


def test_tax_payable_is_deducted_from_reported_account_equity(tmp_path):
    store = Store(tmp_path); state = account(store, cash="1000")
    state["tax_payables"] = {"explicit-fixture-obligation": "25.00"}
    mark = service.valuation(state, {"date": T, "current": {"A": {"close": "10"}}})
    assert mark["equity"] == "1975.00" and mark["tax_payables"] == "25.00"


def test_late_incomplete_original_still_blocks_old_right_after_all_shares_sold(tmp_path):
    store = Store(tmp_path); initial = account(store)
    execution.publish_plan(store, draft(initial, sells=[sell()]), business_event_id="sell")
    execution.execute_open(store, "account", E, opening("A"), business_event_id="open")
    assert not execution.get_account(store, "account")["lots"]
    corporate.process(store, issue_dataset(issue()), "account", NEXT, phase="after_close")
    state = execution.get_account(store, "account")
    assert len(state["corporate_blocks"]) == 1
    block = next(iter(state["corporate_blocks"].values()))
    assert block["source_issue"]["raw_row"]["source_ref"] == "raw-dividend"
    mark = service.valuation(state, {"date": NEXT, "current": {}})
    assert mark["status"] == "unknown" and mark["equity"] is None
    corporate.process(store, issue_dataset(issue()), "account", NEXT, phase="after_close")
    assert execution.get_account(store, "account") == state
    assert check_journal(store)["status"] == "verified"


def test_applied_exact_share_revision_clears_only_verified_opening_flags(tmp_path):
    store = Store(tmp_path); initial = account(store, lots=[lot(quantity=200)])
    execution.publish_plan(store, draft(initial, sells=[sell(quantity=200)]), business_event_id="sell")
    item = action(stk_div="0.5", stk_co_rate="0.5", div_listdate="20261026", cash_div_tax="0")
    item.update(taxable_stock_per_share="0", tax_treatment_source_refs=["raw-dividend"], bonus_tax_acquisition_date=E)
    item["revision_id"] = corporate._action_revision(item)
    data = dataset([item])
    market = opening("A")
    market["A"].update(corporate_action_pending=True, share_unit_changed=True,
        corporate_action_check={"schema_version": MARKET_CHECK, "date": E,
            "effect_revisions": [item["revision_id"]], "unresolved": False, "source_refs": ["raw-dividend"],
            "coverage_complete": True, "unresolved_issue_ids": []})
    assert corporate.opening_after_actions(data, initial, E, market)["A"]["corporate_action_pending"]
    corporate.process(store, data, "account", T, phase="after_close")
    corporate.process(store, data, "account", E, phase="before_open")
    state = execution.get_account(store, "account")
    ready = corporate.opening_after_actions(data, state, E, market)
    assert market["A"]["corporate_action_pending"] is True
    assert ready["A"]["corporate_action_pending"] is False and ready["A"]["share_unit_changed"] is False
    assert ready["A"]["corporate_action_settlement"]["verified_revisions"] == [item["revision_id"]]
    incomplete = deepcopy(market); incomplete["A"]["corporate_action_check"]["unresolved"] = True
    incomplete["A"]["corporate_action_check"]["coverage_complete"] = False
    assert corporate.opening_after_actions(data, state, E, incomplete)["A"]["corporate_action_pending"]
    wrong = deepcopy(market); wrong["A"]["corporate_action_check"]["effect_revisions"] = ["wrong-version"]
    assert corporate.opening_after_actions(data, state, E, wrong)["A"]["corporate_action_pending"]
    result = execution.execute_open(store, "account", E, ready, business_event_id="adjusted-open")
    assert [fill["quantity"] for fill in result["fills"]] == [200]
    assert check_journal(store)["status"] == "verified"


def test_service_execution_completes_source_issue_then_clears_only_its_opening(tmp_path):
    store = Store(tmp_path); initial = account(store, cash="1000")
    execution.publish_plan(store, draft(initial, sells=[sell()]), business_event_id="sell")
    value = issue()
    market_row = {**bar("A", E), **opening("A")["A"], "corporate_action_pending": True,
        "corporate_action_check": {"schema_version": MARKET_CHECK, "date": E, "effect_revisions": [],
            "unresolved": True, "source_refs": ["raw-dividend"], "coverage_complete": True,
            "unresolved_issue_ids": [issue_identity(value)]}}
    data = Dataset({"evidence_kind": "synthetic", "calendar": [T, E, NEXT],
        "securities": [{"security_id": "A", "market": "SZSE", "board": "main", "list_date": "2010-01-01",
            "membership_status": "known"}], "bars": [bar("A", T), market_row, bar("A", NEXT)],
        "corporate_actions": [], "corporate_action_issues": [value]})
    corporate.process(store, data, "account", T, phase="after_close")
    state = execution.get_account(store, "account")
    terms = {"kind": "distribution", "record_date": T, "ex_date": E, "pay_date": NEXT,
        "retained_ratio": "1", "bonus_ratio": "0", "cash_gross_per_share": "1", "taxable_stock_per_share": "0"}
    complete = corporate.complete_source_issue(value, terms, source=source())
    corporate.review_action(store, "account", action=complete, review_ids=list(state["corporate_blocks"]),
        evidence={"reason": "explicit complete fixture", "source_refs": ["raw-dividend"]},
        effective_date=T, business_event_id="resolve-original", source_issue=value,
        registration=corporate.registration_snapshot(store, "account", "A", T))
    result = service.execute_day(store, data, "account", E, event_id="open-full-service")
    assert [fill["quantity"] for fill in result["fills"]] == [100]
    assert not result["account"]["lots"]
    assert result["account"]["receivables"][complete["event_id"]]["remaining_amount"] == "100.00"
    assert service.execute_day(store, data, "account", E, event_id="open-full-service") == result
    assert data.day_versions(E)["A"][0]["corporate_action_pending"] is True
    assert check_journal(store)["status"] == "verified"


@pytest.mark.parametrize("change", [{"date": T}, {"unresolved": 0}, {"effect_revisions": [[]]}, {"source_refs": []}])
def test_market_clearance_contract_rejects_ambiguous_proof(change):
    value = {"schema_version": MARKET_CHECK, "date": E, "effect_revisions": [], "unresolved": False, "source_refs": ["raw"],
        "coverage_complete": True, "unresolved_issue_ids": []}
    with pytest.raises(ResearchBlocked):
        validate_market_check({**value, **change}, E)


def test_incomplete_original_can_be_completed_through_api_and_restored(v04_api_client, tmp_path):
    client, store = v04_api_client
    original, _ = unprocessed(store)
    data = service.load_dataset(store, original["id"])
    value = issue()
    data.data["corporate_actions"] = []
    data.data["corporate_action_issues"] = [value]
    saved = service.save_dataset(store, data.data)
    data = service.load_dataset(store, saved["id"])
    corporate.process(store, data, "review-account", T, phase="after_close")
    state = execution.get_account(store, "review-account")
    assert state["corporate_blocks"] and not state["corporate_rights"]
    # A later request can contain the identical row at a different position.
    # It must still permit resolving the exact original saved in the block.
    repeated = corporate.normalize_dividend_rows([row(div_proc="预案"), row(cash_div_tax=None)],
        security_map={"A": "000001.SZ"}, source={**source(), "id": "later-response"})["issues"][0]
    assert issue_identity(repeated) == issue_identity(value)
    data.data["corporate_action_issues"] = [repeated]
    saved = service.save_dataset(store, data.data)
    data = service.load_dataset(store, saved["id"])
    view = client.get("/api/v1/v04/accounts/review-account/corporate", params={"dataset_id": saved["id"]}).json()
    assert view["source_issues"][0]["issue_id"] == issue_identity(value)
    proof = upload(client).json()
    terms = {"kind": "distribution", "record_date": T, "ex_date": E, "pay_date": NEXT,
        "retained_ratio": "1", "bonus_ratio": "0", "cash_gross_per_share": "1", "taxable_stock_per_share": "0"}
    request = {"dataset_id": saved["id"], "source_issue_id": issue_identity(value), "security_id": "A",
        "source_id": proof["id"], "terms": terms, "review_ids": list(state["corporate_blocks"]),
        "reason": "完整实施原件明确每股现金与三个日期", "effective_date": NEXT, "business_event_id": "complete-issue"}
    response = client.post("/api/v1/v04/accounts/review-account/corporate/preview", json=request)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert execution.get_account(store, "review-account") == state
    response = client.post("/api/v1/v04/accounts/review-account/corporate/apply", json={"preview_id": preview["id"]})
    assert response.status_code == 200, response.text
    new = execution.get_account(store, "review-account")
    assert new["cash"] == state["cash"] and not new["corporate_blocks"]
    assert len(new["corporate_rights"]) == 1
    corporate.process(store, data, "review-account", NEXT, phase="after_close")
    final = execution.get_account(store, "review-account")
    assert Decimal(final["cash"]) == Decimal(state["cash"]) + 200
    assert not final["corporate_blocks"]
    archive = export_workspace(store)["path"]
    restored = import_workspace(archive, tmp_path / "restored")
    assert execution.get_account(Store(restored["path"]), "review-account") == final



def test_announced_existing_share_transfer_closes_price_uncertainty_before_delivery():
    from lqw.v04_corporate_evidence import issue_may_affect_account
    value = transfer_issue()
    value['market_resolution'].update(kind='issuer_confirmed_existing_share_transfer', announced_on='2023-01-02')
    assert not issue_affects_market(value, '2023-01-04')
    assert issue_may_affect_account(value, {'lots': [{'security_id': 'A'}]}, '2023-01-04', phase='after_close')
    value['market_resolution']['issuer_shares_after'] = '1100000'
    with pytest.raises(ResearchBlocked):
        issue_affects_market(value, '2023-01-04')


def prelisting_issue():
    from lqw.store import digest
    raw = {'div_proc': '实施', 'stk_div': 0, 'cash_div_tax': '.2'}
    return {'code': 'corporate_row_incomplete', 'security_id': 'A',
        'dates': {'imp_ann_date': '19991102'}, 'source_refs': ['issuer-original'],
        'original_row': raw, 'raw_row': {'row_sha256': digest(raw)},
        'market_resolution': {'kind': 'prelisting_cash_distribution', 'security_id': 'A',
            'public_offering_on': '1999-09-20', 'listed_on': '2000-01-20',
            'announced_on': '1999-11-02', 'public_shares_entitled': False,
            'cash_per_old_share': '.2', 'source_refs': ['issuer-original']}}


def test_prelisting_dividend_excludes_public_purchases_but_retains_old_and_unknown_lots():
    from lqw.v04_corporate_evidence import issue_may_affect_account
    value = prelisting_issue()
    assert issue_affects_market(value, '1999-11-22')
    assert not issue_affects_market(value, '2000-01-20')
    for date, expected in [('1999-09-19', True), ('1999-09-20', False), ('2023-01-03', False), (None, True)]:
        owned = {'lots': [{'security_id': 'A', 'buy_date': date}]}
        assert issue_may_affect_account(value, owned, '2023-01-04', phase='after_close') is expected
        sold = {'tax_sales': [{'security_id': 'A', 'acquisition_date': date}]}
        assert issue_may_affect_account(value, sold, '2023-01-04', phase='after_close') is expected


@pytest.mark.parametrize('field,value', [('public_shares_entitled', True), ('public_shares_entitled', 0),
    ('public_offering_on', '2000-02-20'), ('listed_on', '1999-10-01'), ('cash_per_old_share', '.3'),
    ('announced_on', '1999-10-01'), ('security_id', 'B'), ('source_refs', [])])
def test_prelisting_proof_cannot_override_terms_or_dates(field, value):
    item = prelisting_issue(); item['market_resolution'][field] = value
    with pytest.raises(ResearchBlocked):
        issue_affects_market(item, '2023-01-04')


def test_prelisting_original_cannot_be_changed_to_hide_a_share_distribution():
    item = prelisting_issue(); item['original_row']['stk_div'] = 1
    with pytest.raises(ResearchBlocked):
        issue_affects_market(item, '2023-01-04')
