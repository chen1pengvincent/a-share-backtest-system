"""The disk contract is checked against the existing exact Decimal account."""
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lqw.contracts import ResearchBlocked
from lqw.data import open_snapshot, read_snapshot, write_snapshot
from lqw.detail_store import DetailReader, DetailSink
from lqw.engine import Snapshot, iter_history_contexts, make_view, run_backtest
from lqw.market_view import PendingHistory
from tests.test_engine import DAYS, bar, snapshot, spec


class StreamingAccountTests(unittest.TestCase):
    def make_reader(self, root, data):
        manifest = write_snapshot(root, data)
        return open_snapshot(root, manifest["id"])

    def assert_details_equal(self, full, compact, sink):
        for table in ("orders", "fills", "signals", "ledger", "equity_curve", "closed_trades", "open_trades"):
            self.assertEqual(full[table], list(sink.iter_rows(table)), table)
            self.assertEqual(compact["detail_counts"][table], len(full[table]))
        for key in ("metrics", "periods", "slippage_sensitivity", "assumptions", "coverage"):
            self.assertEqual(full[key], compact[key], key)
        self.assertEqual([{key: value for key, value in row.items() if key != "positions"} for row in full["equity_curve"]], compact["equity_curve"])

    def test_reader_and_real_detail_sink_match_all_exact_rows_and_metrics(self):
        data = snapshot({"A": [10, 10, 11, 11, 12], "B": [9, 9, 9, 9, 9]})
        settings = spec({DAYS[0]: {"A": ".45", "B": ".45"}, DAYS[1]: {}, DAYS[2]: {"A": ".5"}, DAYS[3]: {}})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            reader = self.make_reader(root, data)
            full = run_backtest(settings, read_snapshot(root, reader.identity))
            self.assertEqual(full, run_backtest(settings, reader))
            sink = DetailSink(root / "details", rows_per_file=2)
            compact = run_backtest(settings, reader, detail_sink=sink)
            self.assert_details_equal(full, compact, sink)
            self.assertEqual(compact["manifest"]["detail_mode"], "artifact")
            again = run_backtest(settings, reader, detail_sink=DetailSink(root / "details", rows_per_file=2))
            self.assertEqual(compact, again)
            reopened = DetailReader(root / "details", compact["detail_refs"]["detail_id"])
            self.assertEqual(full["orders"], list(reopened.iter_rows("orders")))

    def test_closed_trade_dividend_entitlement_updates_spooled_cycle(self):
        data = snapshot({"A": [10, 10, 10, 9, 9]})
        data["corporate_actions"] = [{"id": "dividend", "kind": "cash_dividend", "security_id": "A", "record_date": DAYS[1],
            "ex_date": DAYS[3], "pay_date": DAYS[4], "amount_per_share": "1"}]
        settings = spec({DAYS[0]: {"A": "1"}, DAYS[1]: {}})
        with tempfile.TemporaryDirectory() as directory:
            sink = DetailSink(Path(directory).resolve())
            full, compact = run_backtest(settings, data), run_backtest(settings, data, detail_sink=sink)
            self.assert_details_equal(full, compact, sink)
            self.assertEqual(full["closed_trades"][0]["dividend_income"], "1000.00")

    def test_late_publications_and_old_context_are_exact_with_disk_pending(self):
        data = snapshot({"A": [10, 11, 12, 13, 14], "B": [9, 8, 7, 6, 5]})
        for row in data["bars"]:
            row["known_at"] = row["date"] + "T15:00:00+08:00"
        bar(data, DAYS[0])["known_at"] = DAYS[3] + "T16:00:00+08:00"
        bar(data, DAYS[1])["known_at"] = DAYS[4] + "T16:00:00+08:00"
        with tempfile.TemporaryDirectory() as directory:
            reader = self.make_reader(Path(directory).resolve(), data)
            disk, memory = make_view(reader), make_view(read_snapshot(Path(directory).resolve(), reader.identity))
            for window in (1, 3, None):
                expected = [[dict(row) for row in context.history("A")] for context in iter_history_contexts(memory, DAYS, {"A"}, window)]
                with patch.object(PendingHistory, "MAX_MEMORY_ROWS", 1):
                    actual, old = [], None
                    for context in iter_history_contexts(disk, DAYS, {"A"}, window):
                        if old is None:
                            old = context
                        self.assertEqual([], list(old.history("A")))
                        actual.append([dict(row) for row in context.history("A")])
                self.assertEqual(expected, actual)
                self.assertIsNone(disk._active_scan)
                self.assertEqual({}, disk.bars)
            self.assertTrue(disk.memory_statistics["pending_spilled"])
            self.assertLessEqual(disk.memory_statistics["peak_history_rows"], 3)

    def test_missing_unused_security_still_blocks_and_scan_closes_on_error(self):
        data = snapshot({"A": [10] * 5, "B": [10] * 5})
        data["bars"].remove(bar(data, DAYS[2], "B"))
        with tempfile.TemporaryDirectory() as directory:
            reader = self.make_reader(Path(directory).resolve(), data)
            with self.assertRaises(ResearchBlocked) as raised:
                run_backtest(spec(), reader)
            self.assertEqual(raised.exception.code, "missing_bar")
            other = self.make_reader(Path(directory).resolve(), snapshot())
            view = make_view(other)
            with self.assertRaisesRegex(RuntimeError, "cancel"):
                with view.scan(DAYS, {"A"}, None, "21:30") as days:
                    next(days)
                    raise RuntimeError("cancel")
            self.assertIsNone(view._active_scan)
            self.assertEqual({}, view.bars)

    def test_controlled_block_removes_unpublished_detail_shards(self):
        data = snapshot()
        bar(data, DAYS[-1])["known_at"] = "2025-01-01T16:00:00+08:00"
        settings = spec({DAYS[0]: {"A": ".5"}, DAYS[-1]: {"A": ".8"}})
        # The final close normally makes no order, so trigger at the penultimate
        # date after several real rows have been durably staged.
        bar(data, DAYS[-2])["known_at"] = "2025-01-01T16:00:00+08:00"
        settings["strategy"]["targets"][DAYS[-2]] = {"A": ".8"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            sink = DetailSink(root, rows_per_file=2)
            with self.assertRaises(ResearchBlocked) as raised:
                run_backtest(settings, data, detail_sink=sink)
            self.assertEqual(raised.exception.code, "decision_price_unavailable")
            self.assertFalse(sink.staging.exists())
            self.assertEqual(sink.active, {})
            self.assertIsNone(sink.result)
            self.assertEqual(list(root.glob("*/manifest.json")), [])

    def test_cleanup_failure_does_not_replace_original_interrupt(self):
        class BrokenCleanup:
            def abort(self):
                raise OSError("cleanup error")
        with patch("lqw.engine._run", side_effect=KeyboardInterrupt("original interrupt")):
            with self.assertRaisesRegex(KeyboardInterrupt, "original interrupt"):
                run_backtest({}, {}, detail_sink=BrokenCleanup())
