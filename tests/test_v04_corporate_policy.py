from decimal import Decimal

import pytest

from lqw.contracts import ResearchBlocked
from lqw.v04_corporate_policy import holding_bucket, normalize_policy, tax_rates


def test_profile_is_explicit_and_does_not_change_old_accounts():
    assert normalize_policy(None) is None
    value = {"tax_profile": "cn_individual_a_share"}
    normalized = normalize_policy(value)
    assert value == {"tax_profile": "cn_individual_a_share"}
    assert normalized["fractional_allocation"] == "explicit_account_evidence"
    with pytest.raises(ResearchBlocked):
        normalize_policy({})
    with pytest.raises(ResearchBlocked):
        normalize_policy({**value, "fractional_allocation": "floor"})


def test_calendar_boundaries_use_months_and_years_not_fixed_day_counts():
    assert holding_bucket("2024-01-31", "2024-02-29") == "at_most_one_month"
    assert holding_bucket("2024-01-31", "2024-03-01") == "at_most_one_year"
    assert holding_bucket("2024-02-29", "2025-02-28") == "at_most_one_year"
    assert holding_bucket("2024-02-29", "2025-03-01") == "over_one_year"
    assert holding_bucket("2025-03-01", "2025-04-01") == "at_most_one_month"


def test_distribution_regime_does_not_change_on_a_later_sale():
    before = tax_rates("2015-09-07", "2014-01-01", sale_date="2016-01-01")
    after = tax_rates("2015-09-08", "2014-01-01", sale_date="2016-01-01")
    assert before["withholding_rate"] == before["final_rate"] == Decimal("0.05")
    assert after["withholding_rate"] == after["final_rate"] == Decimal(0)
    assert tax_rates("2012-12-31", "2012-12-01", sale_date="2013-01-02")["final_rate"] == Decimal("0.10")


def test_unrealized_future_holding_period_is_not_assumed_tax_free():
    value = tax_rates("2025-06-11", "2025-06-01")
    assert value["final_rate"] is None
    assert tax_rates("2025-06-11", "2025-06-01", sale_date="2025-06-12")["final_rate"] == Decimal("0.20")
    with pytest.raises(ResearchBlocked):
        tax_rates("2025-06-11", "2025-06-12")
