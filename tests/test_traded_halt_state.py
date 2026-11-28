from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import sys

import numpy as np
import pytest

from lqw.v04_ingestion import _suspension
from lqw.data_integrity import sha256
from test_data_integrity import make_fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from prepare_traded_halt_repairs import prepare


QUOTE = {"open": 10, "high": 11, "low": 9, "close": 10.5, "vol": 100, "amount": 10}
HALT = {"suspend_type": "S", "suspend_timing": None}


def test_coherent_trade_disproves_full_day_but_keeps_opening_unknown():
    records = [deepcopy(HALT)]
    assert _suspension(records) == (True, True)
    assert _suspension(records, daily_rows=[QUOTE]) == (False, None)
    assert _suspension(records + [{"suspend_type": "R", "suspend_timing": None}], daily_rows=[QUOTE]) == (False, None)
    assert records == [HALT]


@pytest.mark.parametrize("changes", [{"vol": 0}, {"amount": None}, {"open": 12}, {"close": "NaN"}])
def test_missing_invalid_or_contradictory_quote_cannot_resolve_state(changes):
    assert _suspension([HALT], daily_rows=[QUOTE | changes]) == (True, True)
    assert _suspension([HALT], daily_rows=[QUOTE, QUOTE | {"close": 10.2}]) == (True, True)


def test_explicit_full_day_and_malformed_interval_are_not_reinterpreted():
    assert _suspension([HALT | {"suspend_timing": "9:30-15:00"}], daily_rows=[QUOTE]) == (True, True)
    assert _suspension([HALT | {"suspend_timing": "13:00-9:30"}], daily_rows=[QUOTE]) == (None, True)
    assert _suspension([HALT | {"suspend_timing": "10:30-11:00"}], daily_rows=[QUOTE]) == (False, False)


def test_single_auction_price_does_not_disprove_session_halt():
    auction = QUOTE | {"open": 4.29, "high": 4.29, "low": 4.29, "close": 4.29}
    assert _suspension([HALT], daily_rows=[auction]) == (None, None)
    assert _suspension([HALT | {"suspend_timing": "09:30-15:00"}], daily_rows=[auction]) == (True, True)


@pytest.mark.parametrize("timing, expected", [
    ("10:37-", (False, False)), ("10:30:00-", (False, False)),
    ("9:30-", (None, True)), ("09:29:59-", (None, True)),
    ("09:30:01-", (False, False)), ("09:30:60-", (None, True)),
    ("10:00:30-10:30:45", (False, False)),
])
def test_start_only_keeps_missing_end_unknown(timing, expected):
    assert _suspension([HALT | {"suspend_timing": timing}]) == expected


def test_second_precision_resumption_respects_the_opening_boundary():
    assert _suspension([{"suspend_type": "R", "suspend_timing": "09:30:00"}]) == (False, False)
    assert _suspension([{"suspend_type": "R", "suspend_timing": "09:30:01"}]) == (False, True)


@pytest.mark.parametrize("price, expected", [(1, 2), (2, 0)])
@pytest.mark.parametrize("timing, opening", [(None, -1), ("10:37-", 0)])
def test_repair_requires_original_values_equal_to_panel_and_keeps_open_unknown(tmp_path, price, expected, timing, opening):
    base = tmp_path / "base";panel = make_fixture(base)
    panel.arrays["suspended"][1] = -1;panel.arrays["opening_blocked"][1] = 1
    panel.arrays["volume"][1] = 100000 * 10000  # 1,000 hands -> 100,000 fixed-point shares
    panel.arrays["high"][1] = 11000
    panel.arrays["low"][1] = 9000
    np.savez_compressed(base / "bars.npz", **panel.arrays)
    ledger = tmp_path / "ledger";ledger.mkdir()
    observation = tmp_path / "observations";observation.mkdir()
    (observation / "raw").mkdir()
    quote = {"ts_code": "000001.SZ", "trade_date": "20200102", "open": price, "high": price + 0.1,
             "low": price - 0.1, "close": price, "vol": 1000, "amount": 100}

    def response(root, rows):
        path = root / "temp.json"
        path.write_text(json.dumps({"code": 0, "data": {"fields": list(rows[0]),
            "items": [list(r.values()) for r in rows], "has_more": False}}))
        digest = sha256(path);path.rename(root / (digest + ".json"))
        return digest, {"accepted": True, "at_limit": False, "row_count": len(rows), "rows": rows, "response_sha256": digest}

    digest, result = response(ledger, [quote])
    receipt = {"body_path": digest + ".json", "body_sha256": digest, "finished_at": "2026-11-12T01:00:00Z",
               "call": {"params": {"trade_date": "20200102"}, "limit": 6000}, "result": result}
    (ledger / "receipt.json").write_text(json.dumps(receipt))
    with sqlite3.connect(ledger / "budget.sqlite3") as db:
        db.execute("CREATE TABLE attempts(endpoint,status,receipt)")
        db.execute("INSERT INTO attempts VALUES ('daily','accepted','receipt.json')")
    _, result = response(observation / "raw", [HALT | {"ts_code": "000001.SZ", "trade_date": "20200102", "suspend_timing": timing}])
    path = observation / "receipt.json"
    path.write_text(json.dumps({"result": result, "case": {"limit": 6000}, "retrieved_at": "2026-11-12T01:00:00Z"}))
    assessment = tmp_path / "assessment.json"
    assessment.write_text(json.dumps({"observations": [{"security_id": "S1", "date": "2020-01-02", "receipt": str(path)}]}))
    output = tmp_path / "plan.json";prepare(base, assessment, ledger, output)
    plan = json.loads(output.read_text())
    assert len(plan["changes"]) == expected
    if expected:
        assert {r["field"]: r["after"] for r in plan["changes"]} == {"suspended": 0, "opening_blocked": opening}
    else:
        assert plan["unresolved"][0]["reason"] == "quote_values_conflict_with_panel"
