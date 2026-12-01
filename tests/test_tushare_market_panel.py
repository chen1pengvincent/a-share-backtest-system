import json

import numpy as np
import pytest

from lqw import tushare_pull as pull
from lqw.contracts import ResearchBlocked
from lqw.store import Store
from lqw.tushare_market_panel import check_panel_permissions, prepare_market_panel
from test_tushare_pull import Provider, responses


def request(markets=None):
    return {"purpose": "panel", "credential_id": "test-account", "start": "2024-01-02",
            "end": "2024-01-02", "markets": ["sh_main"] if markets is None else markets}


def profile():
    return {"apis": list(pull.FIELDS), "credential_id": "test-account"}


def test_frozen_universe_keeps_the_original_typed_arrays_and_reopens(tmp_path, monkeypatch):
    store = Store(tmp_path / "db", allow_standard_sqlite=True)
    stock = responses("stock_basic", {"list_status": "L"})[0]
    account, options = profile(), request()
    monkeypatch.setattr(pull, "reserve", lambda *args: None)
    arrays = []
    for i in (1, 2):
        run_id = "pull-" + str(i) * 32
        folder = pull.directory(store, run_id)
        if i == 1:
            groups, codes = list(pull.GROUPS), [stock["ts_code"]]
            batches = pull.build_plan(groups, account, options["start"], options["end"], codes)
            plan = dict(options, groups=groups, codes=codes, batches=batches)
        else:
            plan = prepare_market_panel(store, folder, options, [stock], account)
            assert prepare_market_panel(store, folder, options, [stock], account) == plan
            assert plan["security_weekdays_upper_bound"] == 1
            assert plan["codes"] == [stock["ts_code"]] and "stock_basic" not in [b["api"] for b in plan["batches"]]
            assert json.loads((folder / "raw/master/L.json").read_text())["rows"] == [stock]
        for done, batch in enumerate(plan["batches"]):
            pull.pull_batch(store, {"id": run_id, "done": done}, Provider(), batch, {}, lambda: False, lambda msg: None)
        ready = pull.finish_panel(folder, plan)
        assert ready["securities"] == 1
        with np.load(folder / "panel/bars.npz") as f:
            arrays.append(dict(f))
        assert pull.finish_panel(folder, plan) == ready
    assert arrays[0].keys() == arrays[1].keys()
    for field in arrays[0]:
        assert arrays[0][field].dtype == arrays[1][field].dtype
        np.testing.assert_array_equal(arrays[0][field], arrays[1][field])


def test_market_panel_rejects_bse_without_touching_its_original(tmp_path):
    store = Store(tmp_path / "db", allow_standard_sqlite=True)
    raw = tmp_path / "raw.json"
    raw.write_text('{"ts_code":"920001.BJ"}')
    stock = {"ts_code": "920001.BJ", "exchange": "BSE", "market": "北交所", "list_date": "20230103"}
    with pytest.raises(ResearchBlocked, match="北交所交易规则"):
        prepare_market_panel(store, tmp_path / "data", request(["sh_main", "bj"]), [stock], profile())
    assert raw.read_text() == '{"ts_code":"920001.BJ"}' and not (tmp_path / "data").exists()


def test_panel_checks_actual_financial_permissions_on_resume(tmp_path):
    store = Store(tmp_path / "db", allow_standard_sqlite=True)
    account = profile()
    stock = responses("stock_basic", {"list_status": "L"})[0]
    securities = [dict(stock, ts_code=f"{600001+i:06}.SH") for i in range(151)]
    plan = prepare_market_panel(store, tmp_path / "panel-job", request(), securities, account)
    batches = plan["batches"]
    vip_index = next(i for i, batch in enumerate(batches) if batch["api"] == "balancesheet_vip")
    downgrade = dict(account, apis=[api for api in account["apis"] if api != "balancesheet_vip"])
    with pytest.raises(ResearchBlocked, match="balancesheet_vip"):
        check_panel_permissions(plan, downgrade, done=vip_index)
    check_panel_permissions(plan, downgrade, done=len(batches))
    with pytest.raises(ResearchBlocked, match="原来校验的 Token"):
        check_panel_permissions(plan, dict(account, credential_id="different"))
    with pytest.raises(ResearchBlocked, match="daily_basic"):
        prepare_market_panel(store, tmp_path / "bad", request(), [stock],
                             dict(account, apis=[api for api in account["apis"] if api != "daily_basic"]))
    assert not (tmp_path / "bad").exists()
