"""Decision-time rule evidence and explicit simulation-mode regressions."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "audit" / "rebuild"))
from dataset_rules import RuleResolver
import indicators as I
import synth
from lqw.v04_historical_rules import compile_rules

SID = "synthetic-rule-security"
STATE = {"st": False, "delisting": False}


@pytest.fixture(scope="module")
def catalog():
    sources = {key: {"id": key, "sha256": character * 64,
                    "acquired_at": "2026-10-01T00:00:00+08:00", "validated_at": "2026-10-01T01:00:00+08:00"}
               for key, character in (("fixture-original-rule", "a"), ("fixture-announced-change", "b"))}
    entries = []
    for board in ("SH_MAIN", "STAR"):
        for start, end, announced, stamp, source in (
            ("2020-01-01", "2023-08-27", "2019-12-01", ".001", "fixture-original-rule"),
            ("2023-08-28", "9999-12-31", "2023-08-27", ".0005", "fixture-announced-change")):
            rule = {"identity": "fixture", "buy_min": 200 if board == "STAR" else 100,
                    "buy_step": 1 if board == "STAR" else 100, "sell_step": 1 if board == "STAR" else 100,
                    "sell_min": 200 if board == "STAR" else 100, "stamp_tax_sell": stamp,
                    "transfer_fee": ".00001", "t_plus": 1, "price_tick": ".01", "sell_odd_lot": True}
            entries.append({"board": board, "effective_from": start, "effective_to": end,
                            "announced_date": announced, "rule": rule, "price_limit_ratio": ".2" if board == "STAR" else ".1",
                            "initial_unrestricted_sessions": 0, "source_refs": [source],
                            "clauses": ["explicit test rule"], "cost_evidence": "synthetic"})
    return compile_rules(entries, sources)


def actual_resolver(catalog, *, board="main", overrides=None):
    security = synth.security(SID, "688001.SH" if board == "star" else "600001.SH", board=board)
    calendar = synth.trading_days(date(2023, 1, 2), 200)
    meta = {"historical_rule_catalog": catalog, "execution_rule_overrides": overrides or {}}
    # No price arrays exist on this panel. A real-catalog resolver cannot
    # obtain any future observation by accidentally indexing a market row.
    return RuleResolver(SimpleNamespace(meta=meta, calendar=calendar, securities=[security]))


def test_actual_rule_change_is_not_imported_before_announcement(catalog):
    resolver = actual_resolver(catalog)
    planned = resolver.signal("2023-08-25", "2023-08-28", SID, STATE)
    actual = resolver.opening("2023-08-28", SID, STATE)
    assert Decimal(planned["rule"]["stamp_tax_sell"]) == Decimal("0.001")
    assert Decimal(actual["rule"]["stamp_tax_sell"]) == Decimal("0.0005")
    assert planned["rule_evidence"]["historical_availability"]["announced_no_later_than_date"] < "2023-08-25"
    assert actual["rule_evidence"]["source_refs"]


def same_day_document_revision(catalog):
    changed = deepcopy(catalog)
    for entry in changed['entries']:
        if entry['effective_from'] == '2023-08-28':
            entry['announced_date'] = '2023-08-28'
            entry['rule']['stamp_tax_sell'] = '.001'
    return compile_rules(changed['entries'], changed['sources'])


def test_document_revision_with_unchanged_terms_executes_using_prior_knowledge(catalog):
    from lqw.v04_execution import _execution_rule
    revised = same_day_document_revision(catalog)
    resolver = actual_resolver(revised)
    planned = resolver.signal('2023-08-25', '2023-08-28', SID, STATE)
    actual = resolver.opening('2023-08-28', SID, STATE)
    assert actual['status'] == 'known'
    proof = actual['rule_evidence']
    continuity = proof['applicability']
    assert continuity['kind'] == 'unchanged_terms_across_same_day_document_revision'
    assert proof['historical_availability']['announced_no_later_than_date'] == '2019-12-01'
    assert continuity['replacement_evidence']['historical_availability']['announced_no_later_than_date'] == '2023-08-28'
    assert set(proof['source_refs']) == {'a' * 64, 'b' * 64}
    rule, problem = _execution_rule(
        {'rule': planned['rule'], 'execute_date': '2023-08-28', 'side': 'sell'},
        {'date': '2023-08-28', 'rule': actual['rule'], 'rule_evidence': proof})
    assert problem is None and rule.stamp_tax_sell == Decimal('.001')
    # Even arbitrary future document edits must not enter the prior decision.
    altered = deepcopy(revised)
    for entry in altered['entries']:
        if entry['effective_from'] == '2023-08-28':
            entry['rule']['price_tick'] = '.05'
    assert actual_resolver(altered).signal('2023-08-25', '2023-08-28', SID, STATE) == planned


@pytest.mark.parametrize('field,value', [('stamp_tax_sell', '.0005'), ('price_tick', '.05'),
    ('buy_step', 200), ('t_plus', 2), ('max_order_quantity', 200000)])
def test_real_same_day_term_change_stays_unknown_even_with_simulation_override(catalog, field, value):
    revised = same_day_document_revision(catalog)
    for entry in revised['entries']:
        if entry['effective_from'] == '2023-08-28':
            entry['rule'][field] = value
    resolver = actual_resolver(revised, overrides={'fees': {'stamp_tax_sell': '.001'}})
    assert resolver.opening('2023-08-28', SID, STATE)['status'] == 'unknown'


def test_same_day_price_limit_change_is_not_an_unchanged_rule(catalog):
    revised = same_day_document_revision(catalog)
    for entry in revised['entries']:
        if entry['effective_from'] == '2023-08-28':
            entry['price_limit_ratio'] = '.2'
    assert actual_resolver(revised).opening('2023-08-28', SID, STATE)['status'] == 'unknown'


def test_simulation_quantity_and_fee_modes_apply_to_both_resolutions(catalog):
    overrides = {"quantity_mode": "jq_100", "fees": {"stamp_tax_sell": "0.0005", "transfer_fee": "0"}}
    resolver = actual_resolver(catalog, board="star", overrides=overrides)
    before = deepcopy(catalog)
    for result in (resolver.signal("2023-09-15", "2023-09-18", SID, STATE),
                   resolver.opening("2023-09-18", SID, STATE)):
        rule = result["rule"]
        assert (rule["buy_min"], rule["buy_step"], rule["sell_step"]) == (200, 100, 100)
        assert rule["stamp_tax_sell"] == "0.0005" and rule["transfer_fee"] == "0"
        assert result["rule_evidence"]["simulation_overrides"] == overrides
    assert catalog == before
    native = actual_resolver(catalog, board="star").opening("2023-09-18", SID, STATE)
    assert native["rule"]["buy_step"] == 1


def fixture_panel(tmp_path, *, ratio=".2", style="limited"):
    days = ["2026-06-01", "2026-06-02", "2026-06-03"]
    rule = {"identity": "synthetic-rule", "buy_min": 100, "buy_step": 100, "sell_step": 100,
            "stamp_tax_sell": ".001", "transfer_fee": "0", "t_plus": 1,
            "price_tick": ".01", "sell_odd_lot": True}
    bars = [synth.bar(day, 10, 10, 10, 10, prev_close=10, limit_pct=Decimal(ratio), limit_style=style)
            for day in days]
    root = synth.write_dataset(tmp_path / "data", days, [synth.security(SID, "600001.SH")], {SID: bars}, [rule])
    return I.load(root)


@pytest.mark.parametrize("ratio", [".05", ".2"])
def test_synthetic_ratio_is_explicit_and_does_not_default_to_ten_percent(tmp_path, ratio):
    panel = fixture_panel(tmp_path, ratio=ratio)
    resolver = RuleResolver(panel)
    result = resolver.signal(panel.calendar[0], panel.calendar[1], SID, STATE)
    assert result["status"] == "known"
    assert Decimal(result["price_limits"]["up_ratio"]) == Decimal(ratio)
    # A default fixture has no separately projected terms_rule; the current
    # day's stated rule remains usable, without reading the next day.
    assert result["rule"]["identity"] == "synthetic-rule"
    panel.arrays["rule"][1] = -1
    panel.meta["synthetic_price_limits"][SID][panel.calendar[1]]["up_ratio"] = ".5"
    assert resolver.signal(panel.calendar[0], panel.calendar[1], SID, STATE) == result


def test_synthetic_unlimited_market_is_not_given_an_invented_price_cap(tmp_path):
    panel = fixture_panel(tmp_path, style="unlimited")
    result = RuleResolver(panel).signal(panel.calendar[0], panel.calendar[1], SID, STATE)
    assert result["status"] == "known_unrestricted"
    assert result["price_limits"]["limited"] is False
    assert result["price_limits"]["up_ratio"] is None


def test_synthetic_missing_limit_terms_fail_closed(tmp_path):
    panel = fixture_panel(tmp_path)
    panel.meta.pop("synthetic_price_limits")
    result = RuleResolver(panel).signal(panel.calendar[0], panel.calendar[1], SID, STATE)
    assert result["status"] == "unknown" and result["rule"] is None


def test_preflight_equivalence_preserves_dates_risk_ipo_and_identity_boundaries(catalog):
    calendar = synth.trading_days(date(2023, 1, 2), 200)
    securities = [synth.security(sid, '600001.SH') for sid in ('old1', 'old2', 'ipo', 'delisted', 'invalid', 'special')]
    securities[0]['list_date'] = '2010-01-01'
    securities[1]['list_date'] = '2011-01-01'
    securities[2]['list_date'] = '2023-08-25'
    securities[3]['delist_date'] = '2023-08-28'
    securities[4]['list_date'] = '2023-08-26'  # Not an exchange session.
    specific = deepcopy(catalog)
    specific['special_listing_rules'] = [{'security_id': 'special'}]
    resolver = RuleResolver(SimpleNamespace(meta={'historical_rule_catalog': specific}, calendar=calendar, securities=securities))
    key = resolver.preflight_shared_key('2023-08-25', 'old1', STATE, '2023-08-28')
    assert key is not None
    assert key == resolver.preflight_shared_key('2023-08-25', 'old2', STATE, '2023-08-28')
    for sid in ('ipo', 'delisted', 'invalid', 'special'):
        assert resolver.preflight_shared_key('2023-08-25', sid, STATE, '2023-08-28') is None
    for state in ({'st': None, 'delisting': False}, {'st': False, 'delisting': True}, {**STATE, 'special_state': 'transfer'}):
        assert resolver.preflight_shared_key('2023-08-25', 'old1', state, '2023-08-28') is None
    assert key != resolver.preflight_shared_key('2023-08-25', 'old1', {**STATE, 'st': True}, '2023-08-28')
    assert key != resolver.preflight_shared_key('2023-08-25', 'old1', STATE)
    assert key != resolver.preflight_shared_key('2023-08-28', 'old1', STATE, '2023-08-29')


def test_preflight_grouping_matches_individual_resolution_with_unknowns(catalog, tmp_path, monkeypatch):
    from lqw.data_integrity import DataQualityGate, DataRequirementPlanner, infer_requirement
    from test_data_integrity import make_fixture, spec_fixture
    make_fixture(tmp_path / 'panel')
    panel = I.load(tmp_path / 'panel')
    panel.meta.update(evidence_kind='real_test', historical_rule_catalog=catalog)
    for stock in panel.securities:
        stock.update(board='main', market='SSE', list_date='2010-01-01', delist_date=None)
    # Both ordinary names share successful rules on some dates. An unknown
    # risk state and an ST rule missing from this catalog must still be reported.
    panel.arrays['st'][2] = -1
    panel.arrays['st'][4] = 1
    spec = spec_fixture()
    plan = DataRequirementPlanner(panel).plan(infer_requirement(spec, '2020-01-01', '2020-01-07'))
    grouped = DataQualityGate(panel); grouped._rules(plan)
    monkeypatch.setattr(RuleResolver, 'preflight_shared_key', lambda *args: None)
    individual = DataQualityGate(panel); individual._rules(plan)
    assert grouped.groups == individual.groups
    assert grouped.counters['rule_equivalent_checks_reused'] > 0
    assert grouped.counters['rule_contract_checks'] == individual.counters['rule_resolution_calls']
    assert grouped.counters['MISSING'] == individual.counters['MISSING'] > 0
