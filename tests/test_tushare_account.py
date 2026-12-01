import json

import httpx
import pytest

from lqw.contracts import ResearchBlocked
from lqw.data import TushareClient
from lqw.tushare_account import TIER_PROBES, account_details, confirmed_probe_floor, validate_reported_points


def test_real_configuration_uses_only_official_https_for_the_single_row_example(monkeypatch):
    monkeypatch.setenv("TUSHARE_API_URL", "https://untrusted.invalid")
    api = "ci_index_weight_d"
    probe = TIER_PROBES[api]

    def handle(request):
        assert request.url.scheme == "https" and request.url.host == "api.tushare.pro"
        body = json.loads(request.content)
        assert body == {"api_name": api, "token": "unit-test", "params": {**probe["params"], "limit": 1},
                        "fields": probe["fields"]}
        return httpx.Response(200, json={"code": 0, "data": {"fields": ["ts_code", "trade_date"],
                                        "items": [["CI005001.CI", "20261109"]]}})

    with TushareClient("unit-test", transport=httpx.MockTransport(handle), max_attempts=1,
                       field_contract={api: probe["fields"]}) as client:
        result = client.request(api, probe["params"], limit=1)
    assert confirmed_probe_floor(api, result) == 10000
    assert confirmed_probe_floor(api, dict(result, rows=[])) is None
    assert confirmed_probe_floor(api, dict(result, rows=[{"ts_code": "CI005001.CI", "trade_date": "19990101"}])) is None
    assert confirmed_probe_floor(api, dict(result, accepted=False)) is None
    for other in ("hk_income", "cyq_perf", "user"):
        assert confirmed_probe_floor(other, result) is None


@pytest.mark.parametrize(("reported", "floor", "tier", "rpm"), [
    (None, None, None, 50), (None, 2000, 2000, 200), (None, 5000, 5000, 500),
    (None, 10000, 10000, 500), (15000, 10000, 15000, 500), ("17950", None, 15000, 50),
    (0, None, None, 50)])
def test_account_points_and_entitlements_remain_independent(reported, floor, tier, rpm):
    profile = {"reported_points": reported, "verified_floor": floor}
    if floor == 10000:
        profile["verified_probes"] = ["ci_index_weight_d"]
    info = account_details(profile)
    assert info["account_tier"] == tier and info["regular_rpm"] == rpm
    assert info["points"] is None
    assert info["display_points"] == (int(reported) if reported is not None else None)
    assert info["points_source"] == ("unknown" if reported is None else "self_reported")
    assert bool(info["verified_capabilities"]) == (floor == 10000)
    if tier == 15000:
        assert "15000" in info["special_terms"]
    assert account_details({"points": None, "apis": ["hk_income"]})["verified_floor"] is None


@pytest.mark.parametrize("bad", [True, "1e4", 1000.1, -5, [], "1"*17])
def test_reported_points_must_be_exact_nonnegative_integers(bad):
    with pytest.raises(ResearchBlocked):
        validate_reported_points(bad)
    assert validate_reported_points(None) is None and validate_reported_points("") is None
    assert validate_reported_points(" 15012 ") == 15012


def test_chip_daily_allowance_uses_the_documented_fifteen_thousand_tier():
    from lqw.tushare_account import endpoint_limits
    profile = {"verified_floor":10000, "limits":{"rpm":500}}
    entry = {"api":"cyq_chips", "rpm":200}
    assert endpoint_limits(entry, profile) == {"endpoint_rpm":200, "endpoint_per_day":200000}
    assert endpoint_limits(entry, {**profile, "reported_floor":15000}) == {"endpoint_rpm":200, "endpoint_per_day":None}


def test_real_catalog_obeys_shared_permission_table_and_lower_account_rate():
    from lqw.tushare_account import endpoint_limits
    from lqw.tushare_catalog_jobs import catalog_entries
    rows = {entry["api"]: entry for entry in catalog_entries()["entries"]}
    high = {"verified_floor": 10000, "limits": {"rpm": 500}}
    low = {"limits": {"rpm": 50}}
    expected = {"rt_k": 50, "rt_idx_k": 50, "rt_sw_k": 50, "rt_etf_k": 50,
                "rt_etf_sz_iopv": 50, "news": 400, "major_news": 400, "cctv_news": 400,
                "monetary_policy": 200, "report_rc": 300, "cyq_perf": 300,
                "broker_recommend": 300, "cyq_chips": 200, "daily": 500}
    for api, rate in expected.items():
        assert endpoint_limits(rows[api], high)["endpoint_rpm"] == rate, api
        assert endpoint_limits(rows[api], low)["endpoint_rpm"] == 50, api
    middle = {"verified_floor": 2000, "reported_points": 15000, "limits": {"rpm": 200}}
    assert endpoint_limits(rows["daily"], middle)["endpoint_rpm"] == 200
