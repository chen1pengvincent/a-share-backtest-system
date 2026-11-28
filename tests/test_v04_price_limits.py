from decimal import Decimal

import pytest

from lqw.contracts import ResearchBlocked
from lqw.v04_corporate import mechanical_reference
from lqw.v04_price_limits import price_band, validate_low_price_policy


def fixed(threshold, *, inclusive, floor=False):
    return {"kind":"fixed_change_below", "threshold":threshold, "inclusive":inclusive,
            "change":"0.01", **({"minimum_price":"0.01"} if floor else {})}


@pytest.mark.parametrize("close,policy,expected", [
    ("0.09",fixed("0.1",inclusive=False),("0.10","0.08")),
    ("0.10",fixed("0.1",inclusive=False),("0.11","0.10")),
    ("0.10",fixed("0.1",inclusive=True,floor=True),("0.11","0.09")),
    ("0.11",fixed("0.1",inclusive=True,floor=True),("0.12","0.10")),
    ("0.01",fixed("0.1",inclusive=True,floor=True),("0.02","0.01")),
    ("0.10",{"kind":"minimum_tick_change"},("0.11","0.09")),
    ("0.01",{"kind":"minimum_tick_change","minimum_price":"0.01"},("0.02","0.01")),
])
def test_exact_low_price_boundaries(close,policy,expected):
    actual=price_band(close,tick="0.01",up_ratio="0.05",down_ratio="0.05",low_price_policy=policy)
    assert actual==tuple(map(Decimal,expected))


def test_2020_delisting_threshold_change_is_not_permanent():
    june=price_band("0.06",tick="0.01",up_ratio="0.1",down_ratio="0.1",low_price_policy=fixed("0.1",inclusive=True,floor=True))
    december=price_band("0.06",tick="0.01",up_ratio="0.1",down_ratio="0.1",low_price_policy=fixed("0.05",inclusive=True,floor=True))
    # Both happen to round to one tick at .06; the old exclusive .05 boundary
    # must still differ from the later inclusive .05 rule.
    assert june==december==(Decimal("0.07"),Decimal("0.05"))
    assert price_band("0.05",tick="0.01",up_ratio="0.1",down_ratio="0.1",low_price_policy=fixed("0.05",inclusive=False))==(Decimal("0.06"),Decimal("0.05"))
    assert price_band("0.05",tick="0.01",up_ratio="0.1",down_ratio="0.1",low_price_policy=fixed("0.05",inclusive=True,floor=True))==(Decimal("0.06"),Decimal("0.04"))


def test_no_policy_keeps_legacy_calculation():
    assert price_band("0.10",tick="0.01",up_ratio="0.05",down_ratio="0.05")== (Decimal("0.11"),Decimal("0.10"))
    assert mechanical_reference([],"10",tick="0.01",up_ratio="0.1",down_ratio="0.1")=={
        "reference_price":"10","upper_price":"11.00","lower_price":"9.00","corporate_action_revisions":[],"source_refs":[]}


@pytest.mark.parametrize("bad", [
    {},{"kind":"guess"},{"kind":"minimum_tick_change","threshold":"0.1"},
    fixed("0.001",inclusive=True),fixed("-0.1",inclusive=True),
    {**fixed("0.1",inclusive=True),"inclusive":1},
    {**fixed("0.1",inclusive=True),"minimum_price":"NaN"},
])
def test_incomplete_or_invalid_price_policy_is_rejected(bad):
    with pytest.raises(ResearchBlocked):
        validate_low_price_policy(bad,"0.01")


def test_daily_contract_validation_keeps_precise_policy_and_rejects_bad_policy(tmp_path):
    from lqw import v04_ingestion as ingestion, v04_service as service
    from lqw.store import Store
    from test_v04_ingestion import setup, DAY, NOW
    store=Store(tmp_path)
    config=setup(store)
    seed=service.load_dataset(store,config["definition"]["seed_dataset_id"])
    item=seed.data["refresh_contracts"]["DEMO_01"][0]
    policy={"kind":"minimum_tick_change","minimum_price":"0.01"}
    item["price_limits"]["low_price_policy"]=policy
    selected=ingestion._contract(seed,"DEMO_01",DAY,"2026-10-23",NOW)
    assert selected["price_limits"]["low_price_policy"]==policy
    item["price_limits"]["low_price_policy"]={"kind":"guess"}
    assert ingestion._contract(seed,"DEMO_01",DAY,"2026-10-23",NOW) is None


def test_corporate_reference_uses_policy_after_quantity_unit_conversion():
    from test_v04_corporate_actions import action
    item=action(cash_div_tax="0",cash_div="0",stk_div="1",stk_co_rate="1",div_listdate="20261023")
    # A two-for-one event turns .20 into .10 before the price-band exception.
    result=mechanical_reference([item],"0.20",tick="0.01",up_ratio="0.05",down_ratio="0.05",
                                low_price_policy=fixed("0.1",inclusive=True,floor=True))
    assert Decimal(result["reference_price"])==Decimal("0.10")
    assert Decimal(result["upper_price"])==Decimal("0.11") and Decimal(result["lower_price"])==Decimal("0.09")
