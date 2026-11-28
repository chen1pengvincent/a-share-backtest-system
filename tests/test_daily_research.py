"""Hand-created market values; these tests never compute the real case return."""
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import pytest

from lqw.contracts import ResearchBlocked
from lqw.daily_contract import make_contract, baseline_spec, BASE_CASH, ALT_CASH
from lqw.daily_research import require_qualification
from lqw.engine import run_backtest, Snapshot
from lqw.akshare_provider import budget_status, request_tushare_in_family, ProviderError

SID = "CN_A_SZ_SDB_1991"
PLAN_ARCHIVE = Path(__file__).resolve().parents[1] / "evidence/daily-research-20261011"


def artificial_input():
    if not PLAN_ARCHIVE.is_dir():
        pytest.skip("精简交接包未附历史归档 evidence/daily-research-20261011")
    plan = json.loads((PLAN_ARCHIVE / "research-plan-v2.json").read_bytes())
    days = []
    day = date(2024, 11, 1)
    while day <= date(2025, 12, 31):
        if day.weekday() < 5:
            days.append(day.isoformat())
        day += timedelta(days=1)
    bars = [{"date": d, "security_id": SID, "open": "10", "high": "10", "low": "10", "close": "10", "volume": "10000000",
        "limit_up": "11", "limit_down": "9", "suspended": False, "state": "normal", "known_at": None,
        "model_available_at": d + "T15:00:00+08:00"} for d in days]
    # Prices and calendars here are deliberately artificial and never published.
    data = {"evidence": "research_model", "daily_research": make_contract(plan), "quality": {"complete": True},
        "price_basis": "raw", "volume_unit": "shares", "calendar": days, "bars": bars,
        "securities": [{"security_id": SID, "board": "SZ_MAIN", "list_date": "1991-04-03"}],
        "rules": [{"board": "SZ_MAIN", "state": "normal", "effective_from": days[0], "buy_min": 100, "buy_step": 100,
            "sell_step": 100, "sell_odd_lot": True, "price_tick": ".01", "stamp_tax_sell": "0", "transfer_fee": "0", "t_plus": 1,
            "source": "hand_created_test_only", "source_refs": ["artificial"], "known_at": None}],
        "corporate_actions": [{"id": "hand-dividend", "security_id": SID, "kind": "cash_dividend", "record_date": "2025-01-03",
            "ex_date": "2025-01-06", "pay_date": "2025-01-06", "amount_per_share": "1", "known_at": None}],
        "benchmark": [{"date": d, "close": "100"} for d in days], "benchmark_kind": "price_index"}
    spec = baseline_spec(data["daily_research"])
    spec.update(initial_cash="10000", commission_rate="0", minimum_commission="0", slippage_bps="0")
    spec["strategy"] = {"kind": "constant_weight", "price_basis": "raw", "weights": {SID: ".95"}, "priority": [SID]}
    return data, spec


class DailyModelTests(unittest.TestCase):
    def test_cash_after_close_and_no_double_equity(self):
        data, spec = artificial_input()
        result = run_backtest(spec, data)
        day = next(r for r in result["equity_curve"] if r["date"] == "2025-01-06")
        self.assertEqual(day["cash"], "1900.00")
        self.assertEqual(day["equity"], "10900.00")
        self.assertEqual(day["receivables"], "0")
        payment = next(r for r in result["ledger"] if r["kind"] == "dividend_payment")
        self.assertEqual(payment["amount"], "900.00")
        self.assertEqual(payment["phase"], "after_close_before_equity_and_signal")
        self.assertTrue(all(o["decision_date"] < o["execution_date"] for o in result["orders"]))
        self.assertEqual(result["manifest"]["research_classification"]["classification"], "exploratory")
        spec["cash_payment_timing"] = ALT_CASH
        alternate = run_backtest(spec, data)
        self.assertEqual(alternate["manifest"]["selected_execution_assumptions"]["cash_payment"], ALT_CASH)
        self.assertTrue(any("开盘前（预登记替代情景）" in warning for warning in alternate["warnings"]))
        self.assertFalse(any(warning.startswith("派息日收盘后现金可用") for warning in alternate["warnings"]))
        self.assertNotIn("phase", next(r for r in alternate["ledger"] if r["kind"] == "dividend_payment"))
        self.assertEqual(result["equity_curve"], alternate["equity_curve"])

    def test_future_volume_cannot_change_frozen_order(self):
        data, spec = artificial_input()
        first = run_backtest(spec, data)
        changed = deepcopy(data)
        next(r for r in changed["bars"] if r["date"] == "2025-01-02")["volume"] = "1"
        second = run_backtest(spec, changed)
        self.assertEqual(first["orders"][0], second["orders"][0])

    def test_known_no_fill_and_missing_price(self):
        for change, reason in (({"suspended": True}, "suspended"), ({"open": "11", "high": "11"}, "limit_up_no_queue_evidence")):
            with self.subTest(change=change):
                data, spec = artificial_input()
                next(r for r in data["bars"] if r["date"] == "2025-01-02").update(change)
                result = run_backtest(spec, data)
                self.assertEqual(result["orders"][0]["status"], "rejected")
                self.assertEqual(result["orders"][0]["reason"], reason)
        data, spec = artificial_input()
        data["bars"][0]["open"] = None
        with self.assertRaisesRegex(ResearchBlocked, "缺少 open"):
            run_backtest(spec, data)

    def test_unknown_timestamps_stay_unknown_and_future_actual_time_wins(self):
        data, spec = artificial_input()
        view = Snapshot(data)
        self.assertIsNone(view.bars["2025-01-02", SID]["known_at"])
        self.assertEqual(view.history_at(SID, "2025-01-02", 1)[0]["date"], "2025-01-02")
        next(r for r in data["bars"] if r["date"] == "2025-01-02")["known_at"] = "2025-01-03T15:00:00+08:00"
        self.assertEqual(Snapshot(data).history_at(SID, "2025-01-02", 1)[0]["date"], "2025-01-01")

    def test_strict_mode_does_not_inherit_daily_qualification(self):
        data, spec = artificial_input()
        data["evidence"] = "verified"
        with self.assertRaisesRegex(ResearchBlocked, "不能改称"):
            run_backtest(spec, data)
        data.pop("daily_research")
        with self.assertRaises(ResearchBlocked) as error:
            run_backtest(spec, data)
        self.assertEqual(error.exception.code, "unverified_contracts")

    def test_scope_and_insufficient_warmup_are_rejected(self):
        data, spec = artificial_input()
        for change in ({"start_date": "2024-11-01"}, {"cash_payment_timing": "instant"},
                       {"strategy": {"kind": "moving_average", "lookback": 100, "weights": {SID: ".95"}}},
                       {"strategy": {"kind": "buy_hold", "weights": {"OTHER": ".95"}}}):
            with self.subTest(change=change), self.assertRaises(ResearchBlocked):
                run_backtest({**spec, **change}, data)
        with self.assertRaisesRegex(ResearchBlocked, "统计检验"):
            require_qualification(None, data, purpose="research")

    def test_incomplete_spec_and_phased_event_do_not_escape_daily_contract(self):
        data, spec = artificial_input()
        spec.pop("initial_cash")
        with self.assertRaises(ResearchBlocked) as error:
            run_backtest(spec, data)
        self.assertEqual(error.exception.code, "daily_spec_incomplete")
        data, spec = artificial_input()
        data["corporate_actions"][0]["schema_version"] = "lqw-corporate-action-v2"
        with self.assertRaises(ResearchBlocked) as error:
            run_backtest(spec, data)
        self.assertEqual(error.exception.code, "daily_corporate_scope")

    def test_budget_is_shared_and_interruption_counts(self):
        class Client:
            def request(self, *args, **kwargs):
                raise RuntimeError("transport failed")
        with tempfile.TemporaryDirectory() as directory, patch("lqw.akshare_provider.ledger_root", return_value=Path(directory)), patch("lqw.akshare_provider.time.sleep"):
            self.assertEqual(budget_status()["tushare"]["attempts"], 21)
            for n in range(11):
                with self.assertRaises(RuntimeError):
                    request_tushare_in_family(Client(), {"api": "daily", "params": {"n": n}, "limit": 1})
            self.assertEqual(budget_status()["tushare"]["attempts"], 32)
            with self.assertRaises(ProviderError):
                request_tushare_in_family(Client(), {"api": "daily", "params": {}, "limit": 1})
            self.assertEqual(budget_status()["tushare"]["attempts"], 32)
