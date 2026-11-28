import io
import json

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import canonical
from test_v04_readiness_converter import MODULE, fixture, original


def setup_alias(tmp_path, *, missing=()):
    _, security, rules, index = fixture(tmp_path, missing=missing)
    security["provider_addresses"] = [{"code": "000002.SZ", "start": "1991-04-03", "end": "2024-01-01"},
        {"code": "000001.SZ", "start": "2024-01-01", "end": None}]
    proof = {security["security_id"]: {"codes": ["000001.SZ", "000002.SZ"], "source_refs": ["alias-official"]}}
    return security, rules, index, proof


def converted(tmp_path, security, rules, index, proof):
    path = tmp_path / ("index-" + str(len(index)) + ".json")
    path.write_text(canonical(index))
    converter = MODULE.Converter(MODULE.Originals([path]), [security], ["2023-01-03"], rules=rules, alias_reuse=proof)
    gaps = io.StringIO()
    return list(converter.rows(gaps))[0], gaps.getvalue()


def test_only_reviewed_alias_chain_restores_raw_observation_and_matched_market_value(tmp_path):
    security, rules, index, proof = setup_alias(tmp_path)
    index.append(original(tmp_path, "daily_basic", {"trade_date": "20230103"},
        [{"ts_code": "000001.SZ", "trade_date": "20230103", "close": 10, "circ_mv": 400}]))
    before, _ = converted(tmp_path, security, rules, index, None)
    after, _ = converted(tmp_path, security, rules, index, proof)
    assert before["close"] is None and before["circ_mv"] is None
    assert after["close"] == "10" and after["circ_mv"] == "400"
    assert "alias-official" in after["field_source_refs"]["close"]
    assert "alias-official" in after["field_source_refs"]["circ_mv"]
    assert MODULE.Converter.address(security, "2023-01-03") == "000002.SZ"


def test_cross_alias_conflicting_values_are_not_selected_by_address_or_request_order(tmp_path):
    security, rules, index, proof = setup_alias(tmp_path)
    index.append(original(tmp_path, "daily", {"ts_code": "000002.SZ", "trade_date": "20230103"},
        [{"ts_code": "000002.SZ", "trade_date": "20230103", "open": 10, "high": 11, "low": 9, "close": 9, "vol": 25, "amount": 30}]))
    first, gaps = converted(tmp_path, security, rules, index, proof)
    second, _ = converted(tmp_path, security, rules, list(reversed(index)), proof)
    assert first["close"] is second["close"] is None
    assert "original_values_conflict" in gaps


def test_obsolete_code_empty_request_does_not_cancel_explicit_alias_suspension(tmp_path):
    security, rules, index, proof = setup_alias(tmp_path, missing={"daily", "suspend_d"})
    index.append(original(tmp_path, "suspend_d", {"ts_code": "000002.SZ", "trade_date": "20230103"}, [],
        fields=["ts_code", "trade_date", "suspend_type", "suspend_timing"]))
    unknown, _ = converted(tmp_path, security, rules, index, proof)
    assert unknown["suspended"] is None
    index.append(original(tmp_path, "suspend_d", {"ts_code": "000001.SZ", "trade_date": "20230103"},
        [{"ts_code": "000001.SZ", "trade_date": "20230103", "suspend_type": "S", "suspend_timing": None}]))
    halted, _ = converted(tmp_path, security, rules, index, proof)
    assert halted["suspended"] is True and halted["opening_blocked"] is True


def test_alias_market_value_cannot_use_a_different_closing_price(tmp_path):
    security, rules, index, proof = setup_alias(tmp_path)
    index.append(original(tmp_path, "daily_basic", {"trade_date": "20230103"},
        [{"ts_code": "000001.SZ", "trade_date": "20230103", "close": 9, "circ_mv": 400}]))
    value, gaps = converted(tmp_path, security, rules, index, proof)
    assert value["circ_mv"] is None and "aliased_daily_basic_close_not_verified" in gaps


def test_reviewed_chain_cannot_add_an_unrelated_security(tmp_path):
    security, rules, index, proof = setup_alias(tmp_path)
    proof[security["security_id"]]["codes"].append("000003.SZ")
    with pytest.raises(ResearchBlocked):
        converted(tmp_path, security, rules, index, proof)
