"""Independent strict-alias boundaries and contradictory sparse evidence."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from lqw.contracts import ResearchBlocked
from test_v04_readiness_alias_reuse import setup_alias, converted
from test_v04_readiness_converter import MODULE, original


def test_verified_alias_does_not_fill_an_unproved_historical_address_gap(tmp_path):
    security, rules, index, proof = setup_alias(tmp_path)
    security["provider_addresses"][0]["end"] = "2022-01-01"
    row, gaps = converted(tmp_path, security, rules, index, proof)
    assert MODULE.Converter.address(security, "2023-01-03") is None
    assert all(row[field] is None for field in ("open", "high", "low", "close", "adj_factor", "circ_mv"))
    assert "historical_address_missing_or_ambiguous" in gaps


@pytest.mark.parametrize("api,target,positive", [
    ("stock_st", "st", {"type": "ST"}),
    ("suspend_d", "suspended", {"suspend_type": "S", "suspend_timing": None}),
])
def test_complete_market_negative_and_explicit_alias_positive_remain_conflicting(tmp_path, api, target, positive):
    security, rules, index, proof = setup_alias(tmp_path, missing={"daily"})
    index.append(original(tmp_path, api, {"ts_code": "000001.SZ", "trade_date": "20230103"},
        [{"ts_code": "000001.SZ", "trade_date": "20230103", **positive}]))
    value, gaps = converted(tmp_path, security, rules, index, proof)
    assert value[target] is None
    assert "state_originals_conflict_or_interval_unresolved" in gaps
    assert "alias-official" in value["field_source_refs"][target]


@pytest.mark.parametrize("api,target", [("stock_st", "st"), ("suspend_d", "suspended")])
def test_only_all_verified_codes_empty_can_prove_identity_wide_negative(tmp_path, api, target):
    security, rules, index, proof = setup_alias(tmp_path, missing={api})
    older = original(tmp_path, api, {"ts_code": "000002.SZ", "trade_date": "20230103"}, [])
    index.append(older)
    unknown, _ = converted(tmp_path, security, rules, index, proof)
    assert unknown[target] is None
    newer = original(tmp_path, api, {"ts_code": "000001.SZ", "trade_date": "20230103"}, [])
    index.append(newer)
    clear, _ = converted(tmp_path, security, rules, index, proof)
    assert clear[target] is False
    assert set(clear["field_source_refs"][target]) == {older["body_sha256"], newer["body_sha256"], "alias-official"}


def test_small_but_nonzero_factor_conflict_cannot_be_rounded_or_prioritized(tmp_path):
    security, rules, index, proof = setup_alias(tmp_path, missing={"adj_factor"})
    values = []
    for code, factor in (("000001.SZ", 1.008), ("000002.SZ", 1.0084)):
        values.append(original(tmp_path, "adj_factor", {"ts_code": code, "trade_date": "20230103"},
            [{"ts_code": code, "trade_date": "20230103", "adj_factor": factor}]))
    index.extend(values)
    for sequence in (index, list(reversed(index))):
        row, gaps = converted(tmp_path, security, rules, sequence, proof)
        assert row["adj_factor"] is None
        assert "original_values_conflict" in gaps
        assert set(row["field_source_refs"]["adj_factor"]) == {value["body_sha256"] for value in values} | {"alias-official"}


def test_review_loader_rejects_wrong_qualification_and_tampered_detail_hash(tmp_path):
    root = Path(__file__).resolve().parents[1]
    original_path = root / "evidence/v04-readiness/price-factor-followup-independent-v2/alias-identity-review/alias-fallback-review.json"
    if not original_path.parent.is_dir():
        pytest.skip("精简交接包未附历史归档 evidence/v04-readiness/price-factor-followup-independent-v2/alias-identity-review")
    review = json.loads(original_path.read_text())
    with pytest.raises(ResearchBlocked):
        MODULE.reviewed_aliases(original_path, "0" * 64)
    changed = deepcopy(review)
    changed["details"]["sha256"] = "0" * 64
    path = tmp_path / "modified-review.json"
    path.write_text(json.dumps(changed))
    with pytest.raises(ResearchBlocked):
        MODULE.reviewed_aliases(path, review["qualification"]["sha256"])


def test_review_loader_rejects_a_changed_official_source_hash(tmp_path):
    root = Path(__file__).resolve().parents[1]
    original_path = root / "evidence/v04-readiness/price-factor-followup-independent-v2/alias-identity-review/alias-fallback-review.json"
    if not original_path.parent.is_dir():
        pytest.skip("精简交接包未附历史归档 evidence/v04-readiness/price-factor-followup-independent-v2/alias-identity-review")
    review = json.loads(original_path.read_text())
    changed = deepcopy(review)
    original = changed["official_identity_sources"][0]
    copied = tmp_path / "changed-official-original.bin"
    copied.write_bytes((root / original["path"]).read_bytes() + b" independent corruption")
    original["path"] = str(copied)
    path = tmp_path / "modified-review.json"
    path.write_text(json.dumps(changed))
    with pytest.raises(ResearchBlocked):
        MODULE.reviewed_aliases(path, review["qualification"]["sha256"])
