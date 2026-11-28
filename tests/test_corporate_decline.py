"""Independent ex-right valuation even when an account does not subscribe."""
import tempfile
from pathlib import Path

import pytest

from lqw.contracts import ResearchBlocked
from lqw.detail_store import DetailSink
from lqw.engine import run_backtest
from tests import test_corporate_actions_v2 as fixture_actions
from tests.test_engine import DAYS, bar, snapshot, spec


def fixture(reference):
    data = snapshot()
    action = fixture_actions.CorporateV2().rights()
    action["stages"]["entitlement"] = fixture_actions.stage(DAYS[3], {} if reference is None else {"reference_price": reference})
    data["corporate_actions"] = [action]
    bar(data, DAYS[3]).update(open=None, close=None, high=None, low=None, suspended=True, volume="0")
    settings = spec({DAYS[0]: {"A": ".4"}}, initial_cash="3000", corporate_action_policy={"rights_issue": "decline"})
    return data, settings


def test_declined_rights_with_suspended_holding_need_ex_right_price():
    data, settings = fixture(None)
    with pytest.raises(ResearchBlocked) as raised:
        run_backtest(settings, data)
    assert raised.value.code == "corporate_valuation"


def test_declined_rights_use_reference_for_remaining_holding_full_and_stream():
    data, settings = fixture("8.33")
    full = run_backtest(settings, data)
    row = full["equity_curve"][3]
    assert row["positions"] == {"A": 100}
    assert row["cash"] == "2000.00"
    assert row["market_value"] == "833.00"
    assert row["equity"] == "2833.00"
    assert row["unrealized_pnl"] == "-167.00"
    with tempfile.TemporaryDirectory() as directory:
        sink = DetailSink(Path(directory).resolve())
        compact = run_backtest(settings, data, detail_sink=sink)
        assert list(sink.iter_rows("equity_curve"))[3] == row
        assert compact["metrics"] == full["metrics"]
