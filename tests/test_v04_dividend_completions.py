from copy import deepcopy

import pytest

from lqw import v04_corporate as corporate
from lqw.contracts import ResearchBlocked
from lqw.v04_corporate_evidence import issue_identity
from test_v04_corporate_actions import row, source


def input_rows():
    return [row(cash_div_tax=None, cash_div=None, stk_div="0.4", stk_bo_rate=None,
                stk_co_rate="0.4", pay_date=None, div_listdate="20261023")]


def completion(parsed):
    return {"issue_id": issue_identity(parsed["issues"][0]),
            "source": {**source(), "id": "issuer-announcement"},
            "terms": {"kind": "distribution", "record_date": "2026-10-22", "ex_date": "2026-10-23",
                      "pay_date": None, "share_available_date": "2026-10-23", "retained_ratio": "1",
                      "bonus_ratio": "0.4", "cash_gross_per_share": "0", "cash_net_per_share": None,
                      "taxable_stock_per_share": "0"}}


def parse(rows=None, **kwargs):
    return corporate.normalize_dividend_rows(rows or input_rows(), security_map={"A": "000001.SZ"},
                                             source=source(), **kwargs)


def test_known_pure_transfer_is_completed_only_with_bound_announcement():
    raw = input_rows()
    before = deepcopy(raw)
    unknown = parse(raw)
    untouched = deepcopy(unknown)
    assert not unknown["actions"] and unknown["issues"][0]["missing_fields"] == ["cash_div_tax"]
    resolved = parse(raw, completions=[completion(unknown)])
    assert not resolved["issues"] and len(resolved["actions"]) == 1
    action = resolved["actions"][0]
    assert action["cash_gross_per_share"] == "0" and action["bonus_ratio"] == "0.4"
    assert action["share_available_date"] == "2026-10-23"
    assert action["source_refs"] == ["issuer-announcement", "raw-dividend"]
    assert {item["id"] for item in action["sources"]} == set(action["source_refs"])
    assert action["raw_rows"] == [unknown["issues"][0]["raw_row"]]
    assert resolved["completed_issues"][0]["original_issue"] == unknown["issues"][0]
    assert raw == before and unknown == untouched


@pytest.mark.parametrize("change", ["identity", "date", "ratio", "duplicate", "tampered_original", "no_source_time"])
def test_wrong_or_conflicting_completions_are_rejected(change):
    parsed = parse()
    item = completion(parsed)
    items = [item]
    if change == "identity":
        item["issue_id"] += "wrong"
    elif change == "date":
        item["terms"]["ex_date"] = "2026-10-24"
    elif change == "ratio":
        item["terms"]["bonus_ratio"] = "0.5"
    elif change == "duplicate":
        items.append(deepcopy(item))
    elif change == "no_source_time":
        item["source"] = {"id": "issuer-announcement"}
    else:
        parsed["issues"][0]["original_row"]["stk_div"] = "0.5"
    with pytest.raises(ResearchBlocked):
        corporate.complete_normalized_dividends(parsed, items)


def test_unrelated_missing_rows_remain_unresolved():
    raw = input_rows()
    raw.append({**raw[0], "end_date": "20251231", "record_date": "20251022", "ex_date": "20251023",
                "div_listdate": "20251023"})
    parsed = parse(raw)
    resolved = parse(raw, completions=[completion(parsed)])
    assert len(resolved["actions"]) == 1 and len(resolved["issues"]) == 1
    assert resolved["issues"][0]["dates"]["ex_date"] == "20251023"
